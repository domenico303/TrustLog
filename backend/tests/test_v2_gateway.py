from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timedelta, timezone
import json
import os
from pathlib import Path
import time
from typing import Any

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode
from eth_account import Account
from eth_utils import keccak
import pytest
from web3 import Web3
from web3.providers import BaseProvider

from app.adapters.blockchain.sepolia import (
    BLOCK_ANCHORED_TOPIC,
    SEPOLIA_CHAIN_ID,
    TRUSTLOG_ANCHOR_ABI,
    SepoliaAnchorGateway,
)
from app.application.ports.blockchain_gateway import (
    AnchorConflictError,
    AnchorStatus,
    PermanentBlockchainError,
    ReadOnlyGatewayError,
    TransientBlockchainError,
)
from app.application.ports.v2 import AnchorGateway
from app.domain.v2 import AnchorJob, PreparedTx

TEST_PRIVATE_KEY = "0xac0974bec39a17e36ba4a6b4d238ff944bacb478cbed5efcae784d7bf4f2ff80"
TEST_WALLET_ADDRESS = Account.from_key(TEST_PRIVATE_KEY).address
TEST_CONTRACT_ADDRESS = Web3.to_checksum_address(
    "0x5FbDB2315678afecb367f032d93F642f64180aa3"
)

SEL_LAST_ANCHORED_ID = keccak(text="lastAnchoredId()")[:4]
SEL_READ_HASH = keccak(text="readHash(uint256)")[:4]
SEL_BLOCK_HASH_BY_ID = keccak(text="blockHashById(uint256)")[:4]
SEL_AUTHORIZED_WRITER = keccak(text="authorizedWriter()")[:4]
SEL_ANCHOR_BLOCK = keccak(text="anchorBlock(uint256,bytes32)")[:4]


class SimulatedSepoliaProvider(BaseProvider):
    """Deterministic in-memory JSON-RPC provider emulating TrustLogAnchor on Sepolia."""

    def __init__(
        self,
        *,
        chain_id: int = SEPOLIA_CHAIN_ID,
        contract_address: str = TEST_CONTRACT_ADDRESS,
        authorized_writer: str = TEST_WALLET_ADDRESS,
    ) -> None:
        super().__init__()
        self.chain_id = chain_id
        self.contract_address = Web3.to_checksum_address(contract_address)
        self.authorized_writer = Web3.to_checksum_address(authorized_writer)
        self.bytecode = b"\x60\x80\x60\x40"
        self.balance_wei = 10**18
        self.block_number = 100
        self.blocks: dict[int, dict[str, Any]] = {
            100: self._make_block(100),
        }

        self.last_anchored_id = 0
        self.hashes: dict[int, bytes] = {}
        self.nonces: dict[str, int] = {}
        self.mempool: dict[str, dict[str, Any]] = {}
        self.receipts: dict[str, dict[str, Any]] = {}
        self.broadcast_calls: list[bytes] = []

        # Fault-injection hooks for tests
        self.fail_next_send_with: Exception | None = None
        self.fail_next_send_rpc_error: dict[str, Any] | None = None
        self.fail_next_receipt_with: Exception | None = None

    def _make_block(self, number: int, salt: bytes = b"") -> dict[str, Any]:
        block_hash = keccak(f"block-{number}".encode() + salt)
        return {
            "number": hex(number),
            "hash": "0x" + block_hash.hex(),
            "parentHash": "0x" + keccak(f"block-{number - 1}".encode()).hex(),
            "timestamp": hex(1_764_500_000 + number * 12),
            "baseFeePerGas": hex(1_000_000_000),
            "transactions": [],
        }

    def advance_blocks(self, count: int = 1) -> int:
        for _ in range(count):
            self.block_number += 1
            self.blocks[self.block_number] = self._make_block(self.block_number)
        return self.block_number

    def reorg_block(self, number: int) -> None:
        self.blocks[number] = self._make_block(number, salt=b"reorged")

    def mine_tx(
        self,
        tx_hash: str,
        *,
        succeed: bool = True,
        override_stored_hash: bytes | None = None,
        emit_event: bool = True,
    ) -> dict[str, Any]:
        tx_key = tx_hash.lower()
        tx = self.mempool[tx_key]
        self.block_number += 1
        blk = self._make_block(self.block_number)
        self.blocks[self.block_number] = blk

        logs: list[dict[str, Any]] = []
        if succeed:
            block_id = tx["block_id"]
            block_hash = override_stored_hash or tx["block_hash"]
            self.hashes[block_id] = block_hash
            self.last_anchored_id = max(self.last_anchored_id, block_id)
            if emit_event:
                logs.append(
                    {
                        "address": self.contract_address,
                        "topics": [
                            "0x" + BLOCK_ANCHORED_TOPIC.hex(),
                            "0x" + tx["block_id"].to_bytes(32, "big").hex(),
                            "0x" + tx["block_hash"].hex(),
                            "0x"
                            + bytes(12).hex()
                            + bytes.fromhex(tx["from"][2:]).hex(),
                        ],
                        "data": "0x",
                        "blockNumber": blk["number"],
                        "transactionHash": tx_key,
                        "transactionIndex": "0x0",
                        "blockHash": blk["hash"],
                        "logIndex": "0x0",
                        "removed": False,
                    }
                )

        receipt = {
            "transactionHash": tx_key,
            "transactionIndex": "0x0",
            "blockHash": blk["hash"],
            "blockNumber": blk["number"],
            "from": tx["from"],
            "to": self.contract_address,
            "cumulativeGasUsed": hex(50_000),
            "gasUsed": hex(50_000),
            "status": "0x1" if succeed else "0x0",
            "logs": logs,
            "logsBloom": "0x" + ("00" * 256),
            "type": "0x2",
        }
        self.receipts[tx_key] = receipt
        return receipt

    def _decode_anchor_call(self, data_hex: str) -> tuple[int, bytes]:
        raw = bytes.fromhex(data_hex[2:] if data_hex.startswith("0x") else data_hex)
        assert raw[:4] == SEL_ANCHOR_BLOCK
        block_id, block_hash = abi_decode(["uint256", "bytes32"], raw[4:])
        return int(block_id), bytes(block_hash)

    def make_request(self, method: str, params: Any) -> dict[str, Any]:
        if method == "eth_chainId":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(self.chain_id)}

        if method == "eth_blockNumber":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(self.block_number)}

        if method == "eth_getCode":
            addr = Web3.to_checksum_address(params[0])
            code = self.bytecode if addr == self.contract_address else b""
            return {"jsonrpc": "2.0", "id": 1, "result": "0x" + code.hex()}

        if method == "eth_getBalance":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(self.balance_wei)}

        if method == "eth_getTransactionCount":
            addr = Web3.to_checksum_address(params[0]).lower()
            return {"jsonrpc": "2.0", "id": 1, "result": hex(self.nonces.get(addr, 0))}

        if method == "eth_maxPriorityFeePerGas":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(1_000_000_000)}

        if method == "eth_gasPrice":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(2_000_000_000)}

        if method == "eth_estimateGas":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(65_000)}

        if method == "eth_getBlockByNumber":
            tag = params[0]
            num = self.block_number if tag in ("latest", "pending") else int(tag, 16)
            return {"jsonrpc": "2.0", "id": 1, "result": self.blocks.get(num)}

        if method == "eth_call":
            call_obj = params[0]
            data_hex = call_obj.get("data") or call_obj.get("input") or "0x"
            raw = bytes.fromhex(data_hex[2:])
            selector = raw[:4]
            if selector == SEL_LAST_ANCHORED_ID:
                encoded = abi_encode(["uint256"], [self.last_anchored_id])
                return {"jsonrpc": "2.0", "id": 1, "result": "0x" + encoded.hex()}
            if selector in (SEL_READ_HASH, SEL_BLOCK_HASH_BY_ID):
                (block_id,) = abi_decode(["uint256"], raw[4:])
                digest = self.hashes.get(int(block_id), bytes(32))
                encoded = abi_encode(["bytes32"], [digest])
                return {"jsonrpc": "2.0", "id": 1, "result": "0x" + encoded.hex()}
            if selector == SEL_AUTHORIZED_WRITER:
                encoded = abi_encode(["address"], [self.authorized_writer])
                return {"jsonrpc": "2.0", "id": 1, "result": "0x" + encoded.hex()}
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {"code": -32000, "message": "execution reverted"},
            }

        if method == "eth_sendRawTransaction":
            raw_hex = params[0]
            raw_bytes = bytes.fromhex(raw_hex[2:] if raw_hex.startswith("0x") else raw_hex)
            self.broadcast_calls.append(raw_bytes)

            if self.fail_next_send_with is not None:
                exc = self.fail_next_send_with
                self.fail_next_send_with = None
                raise exc

            if self.fail_next_send_rpc_error is not None:
                err = self.fail_next_send_rpc_error
                self.fail_next_send_rpc_error = None
                return {"jsonrpc": "2.0", "id": 1, "error": err}

            tx_hash = "0x" + keccak(raw_bytes).hex()
            if tx_hash in self.mempool:
                return {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {"code": -32000, "message": "already known"},
                }

            sender = Web3.to_checksum_address(Account.recover_transaction(raw_bytes))
            # Extract anchorBlock(blockId, blockHash) from signed tx payload via ABI selector
            idx = raw_bytes.find(SEL_ANCHOR_BLOCK)
            assert idx >= 0
            call_data = raw_bytes[idx : idx + 4 + 64]
            block_id, block_hash = self._decode_anchor_call("0x" + call_data.hex())

            self.nonces[sender.lower()] = self.nonces.get(sender.lower(), 0) + 1
            self.mempool[tx_hash] = {
                "hash": tx_hash,
                "from": sender,
                "to": self.contract_address,
                "input": "0x" + call_data.hex(),
                "block_id": block_id,
                "block_hash": block_hash,
            }
            return {"jsonrpc": "2.0", "id": 1, "result": tx_hash}

        if method == "eth_getTransactionReceipt":
            if self.fail_next_receipt_with is not None:
                exc = self.fail_next_receipt_with
                self.fail_next_receipt_with = None
                raise exc
            tx_key = params[0].lower()
            return {"jsonrpc": "2.0", "id": 1, "result": self.receipts.get(tx_key)}

        if method == "eth_getTransactionByHash":
            tx_key = params[0].lower()
            tx = self.mempool.get(tx_key)
            if tx is None:
                return {"jsonrpc": "2.0", "id": 1, "result": None}
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "hash": tx["hash"],
                    "from": tx["from"],
                    "to": tx["to"],
                    "input": tx["input"],
                },
            }

        raise NotImplementedError(f"Unsupported simulated RPC method: {method}")


class InMemoryAnchorStore:
    """Minimal AnchorStore double to verify worker/gateway coordination and retries."""

    def __init__(self, block_id: int, block_hash: bytes) -> None:
        self.gate_open = False
        self.state = "pending"
        self.reason: str | None = None
        self.next_retry_at: datetime | None = None
        self.tx_hash: str | None = None
        self.job = AnchorJob(
            block_id=block_id,
            block_hash=block_hash,
            attempts=0,
            prepared=None,
            lease_id="lease-1",
        )

    def claim_due(self, now: datetime) -> AnchorJob | None:
        if self.state != "pending":
            return None
        if self.next_retry_at is not None and now < self.next_retry_at:
            return None
        return self.job

    def save_prepared(self, job: AnchorJob, attempt: PreparedTx) -> None:
        assert job.lease_id == self.job.lease_id
        self.job = replace(self.job, prepared=attempt)

    def mark_broadcast(self, job: AnchorJob, tx_hash: str) -> None:
        assert job.lease_id == self.job.lease_id
        self.tx_hash = tx_hash

    def confirm(self, job: AnchorJob, tx_hash: str) -> None:
        assert job.lease_id == self.job.lease_id
        self.tx_hash = tx_hash
        self.state = "confirmed"
        self.gate_open = True

    def retry_at(self, job: AnchorJob, when: datetime, reason: str) -> None:
        assert job.lease_id == self.job.lease_id
        new_attempts = self.job.attempts + 1
        self.job = replace(self.job, attempts=new_attempts)
        self.next_retry_at = when
        self.reason = reason
        if new_attempts >= 5:
            self.state = "failed"

    def suspend(self, job: AnchorJob, reason: str) -> None:
        assert job.lease_id == self.job.lease_id
        self.state = "suspended"
        self.reason = reason
        self.gate_open = False


def make_gateway(
    provider: SimulatedSepoliaProvider,
    *,
    private_key: str | None = TEST_PRIVATE_KEY,
    required_confirmations: int = 2,
) -> SepoliaAnchorGateway:
    return SepoliaAnchorGateway(
        web3=Web3(provider),
        contract_address=TEST_CONTRACT_ADDRESS,
        chain_id=SEPOLIA_CHAIN_ID,
        private_key=private_key,
        required_confirmations=required_confirmations,
        abi=TRUSTLOG_ANCHOR_ABI,
    )


def test_prepare_broadcast_and_two_confirmations_flow() -> None:
    provider = SimulatedSepoliaProvider()
    gateway: AnchorGateway = make_gateway(provider)
    block_hash = b"\x11" * 32

    assert gateway.last_anchored_id() == 0
    assert gateway.read_hash(1) is None

    # Local signing does not broadcast or mutate on-chain state
    attempt = gateway.prepare(1, block_hash)
    assert attempt.chain_id == SEPOLIA_CHAIN_ID
    assert attempt.contract == TEST_CONTRACT_ADDRESS
    assert attempt.nonce == 0
    assert attempt.tx_hash.startswith("0x") and len(attempt.tx_hash) == 66
    assert len(attempt.raw_tx) > 0
    assert len(provider.broadcast_calls) == 0
    assert gateway.last_anchored_id() == 0

    # Broadcast submits raw_tx and starts as pending
    tx_hash = gateway.broadcast(attempt)
    assert tx_hash == attempt.tx_hash
    assert gateway.status(tx_hash) == AnchorStatus.PENDING
    assert gateway.status(tx_hash) == "pending"

    # Inclusion block only (1 confirmation) must still be pending
    provider.mine_tx(tx_hash, succeed=True)
    assert gateway.status(tx_hash) == AnchorStatus.PENDING

    # One successor block (2 confirmations) confirms and matches bytes32 readback
    provider.advance_blocks(1)
    assert gateway.status(tx_hash) == AnchorStatus.CONFIRMED
    assert gateway.status(tx_hash) == "confirmed"
    assert gateway.last_anchored_id() == 1
    assert gateway.read_hash(1) == block_hash


def test_status_stays_pending_if_receipt_block_hash_was_reorged() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)
    block_hash = b"\x22" * 32

    attempt = gateway.prepare(1, block_hash)
    tx_hash = gateway.broadcast(attempt)
    receipt = provider.mine_tx(tx_hash, succeed=True)
    receipt_block = int(receipt["blockNumber"], 16)
    provider.advance_blocks(1)

    # Simulate canonical block replacement at the receipt height
    provider.reorg_block(receipt_block)
    assert gateway.status(tx_hash) == AnchorStatus.PENDING


def test_failed_receipt_returns_failed_and_reconcile_does_not_rebroadcast() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)
    block_hash = b"\x33" * 32

    attempt = gateway.prepare(1, block_hash)
    tx_hash = gateway.broadcast(attempt)
    provider.mine_tx(tx_hash, succeed=False)
    provider.advance_blocks(1)

    assert gateway.status(tx_hash) == AnchorStatus.FAILED
    assert gateway.last_anchored_id() == 0
    assert gateway.read_hash(1) is None

    res = gateway.reconcile(1, block_hash, attempt)
    assert res.action == "failed"
    assert res.status == AnchorStatus.FAILED
    assert res.tx_hash == tx_hash
    assert len(provider.broadcast_calls) == 1


def test_restart_after_prepare_before_broadcast_reuses_exact_same_tx() -> None:
    provider = SimulatedSepoliaProvider()
    gateway_before_crash = make_gateway(provider)
    block_hash = b"\x44" * 32

    # Worker calls prepare() and persists PreparedTx, then crashes before broadcast()
    saved_attempt = gateway_before_crash.prepare(1, block_hash)
    assert len(provider.broadcast_calls) == 0

    # After restart, a fresh gateway instance reconciles using saved_attempt
    gateway_after_restart = make_gateway(provider)
    res1 = gateway_after_restart.reconcile(1, block_hash, saved_attempt)
    assert res1.action == "rebroadcast"
    assert res1.status == AnchorStatus.PENDING
    assert res1.tx_hash == saved_attempt.tx_hash
    assert len(provider.broadcast_calls) == 1
    assert provider.broadcast_calls[0] == saved_attempt.raw_tx

    # Calling reconcile again while in mempool must not rebroadcast a duplicate tx
    res2 = gateway_after_restart.reconcile(1, block_hash, saved_attempt)
    assert res2.action == "pending"
    assert res2.tx_hash == saved_attempt.tx_hash
    assert len(provider.broadcast_calls) == 1

    # Once mined with 2 confirmations, reconcile confirms the exact same tx_hash
    provider.mine_tx(saved_attempt.tx_hash, succeed=True)
    provider.advance_blocks(1)
    res3 = gateway_after_restart.reconcile(1, block_hash, saved_attempt)
    assert res3.action == "confirmed"
    assert res3.status == AnchorStatus.CONFIRMED
    assert res3.tx_hash == saved_attempt.tx_hash
    assert gateway_after_restart.read_hash(1) == block_hash


def test_broadcast_is_idempotent_on_already_known_and_nonce_too_low() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)
    attempt = gateway.prepare(1, b"\x55" * 32)

    tx_hash_1 = gateway.broadcast(attempt)
    # Re-sending the exact same signed tx hits "already known" and returns same tx_hash
    tx_hash_2 = gateway.broadcast(attempt)
    assert tx_hash_2 == tx_hash_1

    # Even if RPC reports "nonce too low", existing tx on node reconciles cleanly
    provider.fail_next_send_rpc_error = {"code": -32000, "message": "nonce too low"}
    tx_hash_3 = gateway.broadcast(attempt)
    assert tx_hash_3 == tx_hash_1


def test_hash_conflict_raises_anchor_conflict_error() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)

    # Pre-seed contract with a different hash for block 1
    provider.hashes[1] = b"\x99" * 32
    provider.last_anchored_id = 1

    with pytest.raises(AnchorConflictError):
        gateway.prepare(1, b"\x11" * 32)

    with pytest.raises(AnchorConflictError):
        gateway.reconcile(1, b"\x11" * 32, None)


def test_status_detects_contract_hash_divergence_from_receipt() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)

    attempt = gateway.prepare(1, b"\x11" * 32)
    tx_hash = gateway.broadcast(attempt)
    provider.mine_tx(tx_hash, succeed=True, override_stored_hash=b"\xaa" * 32)
    provider.advance_blocks(1)

    with pytest.raises(AnchorConflictError):
        gateway.status(tx_hash)


def test_transient_timeout_retry_policy_and_gate_behavior() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)
    block_hash = b"\x66" * 32
    store = InMemoryAnchorStore(block_id=1, block_hash=block_hash)
    now = datetime(2026, 12, 1, 12, 0, 0, tzinfo=timezone.utc)

    # Simulate 5 consecutive transient RPC timeouts spaced 30 seconds apart
    for expected_attempt in range(1, 6):
        job = store.claim_due(now)
        assert job is not None
        if job.prepared is None:
            prepared = gateway.prepare(job.block_id, job.block_hash)
            store.save_prepared(job, prepared)
            job = store.claim_due(now)
            assert job is not None and job.prepared is not None

        provider.fail_next_send_with = TimeoutError("RPC request timed out")
        with pytest.raises(TransientBlockchainError):
            gateway.reconcile(job.block_id, job.block_hash, job.prepared)

        store.retry_at(job, now + timedelta(seconds=30), "rpc_timeout")
        assert store.job.attempts == expected_attempt
        assert store.gate_open is False
        now = now + timedelta(seconds=30)

    # After 5 failed attempts the job moves to failed and the gate stays closed
    assert store.state == "failed"
    assert store.gate_open is False
    assert store.claim_due(now) is None
    # Same prepared transaction was reused across every retry (no extra nonce)
    assert store.job.prepared is not None
    assert store.job.prepared.nonce == 0


def test_read_only_gateway_allows_queries_without_private_key() -> None:
    provider = SimulatedSepoliaProvider()
    writer_gateway = make_gateway(provider, private_key=TEST_PRIVATE_KEY)
    readonly_gateway = make_gateway(provider, private_key=None)

    assert readonly_gateway.wallet_address is None
    with pytest.raises(ReadOnlyGatewayError):
        readonly_gateway.prepare(1, b"\x11" * 32)

    attempt = writer_gateway.prepare(1, b"\x11" * 32)
    # Read-only gateway can still broadcast already-signed bytes and verify status/state
    tx_hash = readonly_gateway.broadcast(attempt)
    provider.mine_tx(tx_hash, succeed=True)
    provider.advance_blocks(1)

    assert readonly_gateway.status(tx_hash) == AnchorStatus.CONFIRMED
    assert readonly_gateway.last_anchored_id() == 1
    assert readonly_gateway.read_hash(1) == b"\x11" * 32
    env_info = readonly_gateway.verify_environment()
    assert env_info["chain_id"] == SEPOLIA_CHAIN_ID
    assert env_info["last_anchored_id"] == 1
    assert "wallet_address" not in env_info


def test_validation_errors_and_wrong_chain_id() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)

    with pytest.raises(ValueError):
        gateway.prepare(1, b"\x11" * 31)
    with pytest.raises(ValueError):
        gateway.prepare(1, b"\x11" * 33)
    with pytest.raises(ValueError):
        gateway.prepare(1, bytes(32))
    with pytest.raises(ValueError):
        gateway.prepare(0, b"\x11" * 32)

    wrong_chain_attempt = PreparedTx(
        chain_id=1,
        contract=TEST_CONTRACT_ADDRESS,
        nonce=0,
        tx_hash="0x" + "aa" * 32,
        raw_tx=b"\x01",
    )
    with pytest.raises(PermanentBlockchainError):
        gateway.broadcast(wrong_chain_attempt)

    wrong_chain_provider = SimulatedSepoliaProvider(chain_id=1)
    wrong_chain_gateway = make_gateway(wrong_chain_provider)
    with pytest.raises(PermanentBlockchainError):
        wrong_chain_gateway.verify_environment()


def test_publish_v1_compat_and_status_fallback_without_event_logs() -> None:
    provider = SimulatedSepoliaProvider()
    gateway = make_gateway(provider)
    block_hash = b"\x77" * 32

    tx_hash = gateway.publish(1, block_hash)
    assert tx_hash.startswith("0x")
    provider.mine_tx(tx_hash, succeed=True, emit_event=False)
    provider.advance_blocks(1)

    assert gateway.status(tx_hash) == AnchorStatus.CONFIRMED
    assert gateway.last_anchored_id() == 1
    assert gateway.read_hash(1) == block_hash


def test_embedded_abi_matches_compiled_contract_abi() -> None:
    abi_path = (
        Path(__file__).resolve().parents[2]
        / "blockchain"
        / "contracts"
        / "TrustLogAnchor.abi.json"
    )
    if abi_path.exists():
        compiled_abi = json.loads(abi_path.read_text(encoding="utf-8"))
        assert TRUSTLOG_ANCHOR_ABI == compiled_abi


DEFAULT_TEST_SEPOLIA_CONTRACT = "0xf5b1E260B4ea3A9702f2AcE908f6666035a28038"
DEFAULT_TEST_SEPOLIA_TX_HASH = (
    "0x741cb6ceacfe0df6943fc5ba4082c508668c0e510a4384f73e678625f110121d"
)


@pytest.mark.skipif(
    os.environ.get("TRUSTLOG_RUN_SEPOLIA_READONLY") != "1",
    reason=(
        "Voluntary live read-only Sepolia verification disabled. Set "
        "TRUSTLOG_RUN_SEPOLIA_READONLY=1 and SEPOLIA_RPC_URL (or "
        "SEPOLIA_RPC_URL_FILE) to verify the deployed test anchor without a private key."
    ),
)
def test_live_sepolia_readonly_verify_anchored_block() -> None:
    os.environ.setdefault("TRUSTLOG_CONTRACT_ADDRESS", DEFAULT_TEST_SEPOLIA_CONTRACT)
    expected_block_id = int(os.environ.get("TRUSTLOG_VERIFY_BLOCK_ID", "1"))
    expected_hash = bytes.fromhex(
        os.environ.get("TRUSTLOG_VERIFY_BLOCK_HASH", "11" * 32).removeprefix("0x")
    )
    expected_tx_hash = os.environ.get(
        "TRUSTLOG_VERIFY_TX_HASH", DEFAULT_TEST_SEPOLIA_TX_HASH
    )

    gateway = SepoliaAnchorGateway.from_env(read_only=True)
    assert gateway.wallet_address is None

    env_info = gateway.verify_environment()
    assert env_info["chain_id"] == SEPOLIA_CHAIN_ID
    assert env_info["bytecode_length"] > 0
    assert gateway.last_anchored_id() >= expected_block_id
    assert gateway.read_hash(expected_block_id) == expected_hash
    assert gateway.status(expected_tx_hash) == AnchorStatus.CONFIRMED


@pytest.mark.skipif(
    os.environ.get("TRUSTLOG_RUN_SEPOLIA_LIVE") != "1",
    reason=(
        "Voluntary live Sepolia test disabled. Set TRUSTLOG_RUN_SEPOLIA_LIVE=1, "
        "SEPOLIA_RPC_URL, TRUSTLOG_CONTRACT_ADDRESS and SEPOLIA_PRIVATE_KEY "
        "(or SEPOLIA_PRIVATE_KEY_FILE) to execute."
    ),
)
def test_live_sepolia_anchor_and_readback() -> None:
    gateway = SepoliaAnchorGateway.from_env(read_only=False)
    env_info = gateway.verify_environment()
    assert env_info["chain_id"] == SEPOLIA_CHAIN_ID
    assert env_info["bytecode_length"] > 0
    assert env_info.get("wallet_balance_wei", 0) > 0

    next_block_id = int(env_info["last_anchored_id"]) + 1
    expected_hash = b"\x11" * 32

    attempt = gateway.prepare(next_block_id, expected_hash)
    tx_hash = gateway.broadcast(attempt)

    deadline = time.monotonic() + 180
    final_status = AnchorStatus.PENDING
    while time.monotonic() < deadline:
        final_status = gateway.status(tx_hash)
        if final_status != AnchorStatus.PENDING:
            break
        time.sleep(5)

    assert final_status == AnchorStatus.CONFIRMED
    read_back = gateway.read_hash(next_block_id)
    assert read_back == expected_hash
    assert gateway.last_anchored_id() >= next_block_id

    receipt = gateway._w3.eth.get_transaction_receipt(tx_hash)
    receipt_block = int(receipt["blockNumber"])
    latest_block = int(gateway._w3.eth.block_number)
    confirmations = latest_block - receipt_block + 1
    assert confirmations >= gateway.required_confirmations

    live_summary = {
        "chain_id": gateway.chain_id,
        "contract_address": gateway.contract_address,
        "block_id": next_block_id,
        "expected_hash": "0x" + expected_hash.hex(),
        "tx_hash": tx_hash,
        "receipt_block_number": receipt_block,
        "latest_block_number": latest_block,
        "confirmations": confirmations,
        "read_back_hash": "0x" + read_back.hex(),
        "last_anchored_id": gateway.last_anchored_id(),
    }
    print("\nSEPOLIA_LIVE_RESULT=" + json.dumps(live_summary, indent=2))
