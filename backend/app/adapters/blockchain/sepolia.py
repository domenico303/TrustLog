from __future__ import annotations

from dataclasses import dataclass
import os
from pathlib import Path
from typing import Any, Literal

from eth_account import Account
from eth_utils import keccak
from web3 import Web3
from web3.exceptions import (
    BlockNotFound,
    ContractLogicError,
    TimeExhausted,
    TransactionNotFound,
    Web3RPCError,
)

from app.application.ports.blockchain_gateway import (
    AnchorConflictError,
    AnchorStatus,
    PermanentBlockchainError,
    ReadOnlyGatewayError,
    RecoverableBlockchainGatewayPort,
    TransientBlockchainError,
)
from app.domain.networks import SEPOLIA_CHAIN_ID
from app.domain.v2 import PreparedTx

DEFAULT_REQUIRED_CONFIRMATIONS = 2
DEFAULT_GAS_LIMIT = 120_000
DEFAULT_RPC_TIMEOUT_SECONDS = 20

BLOCK_ANCHORED_TOPIC = bytes(keccak(text="BlockAnchored(uint256,bytes32,address)"))

TRUSTLOG_ANCHOR_ABI: list[dict[str, Any]] = [
    {"inputs": [], "stateMutability": "nonpayable", "type": "constructor"},
    {
        "inputs": [{"internalType": "uint256", "name": "blockId", "type": "uint256"}],
        "name": "BlockAlreadyAnchored",
        "type": "error",
    },
    {"inputs": [], "name": "InvalidBlockHash", "type": "error"},
    {
        "inputs": [
            {"internalType": "uint256", "name": "expected", "type": "uint256"},
            {"internalType": "uint256", "name": "provided", "type": "uint256"},
        ],
        "name": "NonSequentialBlockId",
        "type": "error",
    },
    {
        "inputs": [{"internalType": "address", "name": "caller", "type": "address"}],
        "name": "UnauthorizedAccount",
        "type": "error",
    },
    {
        "anonymous": False,
        "inputs": [
            {
                "indexed": True,
                "internalType": "uint256",
                "name": "blockId",
                "type": "uint256",
            },
            {
                "indexed": True,
                "internalType": "bytes32",
                "name": "blockHash",
                "type": "bytes32",
            },
            {
                "indexed": True,
                "internalType": "address",
                "name": "writer",
                "type": "address",
            },
        ],
        "name": "BlockAnchored",
        "type": "event",
    },
    {
        "inputs": [],
        "name": "CONTRACT_VERSION",
        "outputs": [{"internalType": "string", "name": "", "type": "string"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [
            {"internalType": "uint256", "name": "blockId", "type": "uint256"},
            {"internalType": "bytes32", "name": "blockHash", "type": "bytes32"},
        ],
        "name": "anchorBlock",
        "outputs": [],
        "stateMutability": "nonpayable",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "authorizedWriter",
        "outputs": [{"internalType": "address", "name": "", "type": "address"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
        "name": "blockHashById",
        "outputs": [{"internalType": "bytes32", "name": "", "type": "bytes32"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [],
        "name": "lastAnchoredId",
        "outputs": [{"internalType": "uint256", "name": "", "type": "uint256"}],
        "stateMutability": "view",
        "type": "function",
    },
    {
        "inputs": [{"internalType": "uint256", "name": "blockId", "type": "uint256"}],
        "name": "readHash",
        "outputs": [{"internalType": "bytes32", "name": "", "type": "bytes32"}],
        "stateMutability": "view",
        "type": "function",
    },
]

_ALREADY_KNOWN_MARKERS = (
    "already known",
    "known transaction",
    "already imported",
    "transaction already in pool",
)

_NONCE_TOO_LOW_MARKERS = ("nonce too low",)

_TRANSIENT_RPC_MARKERS = (
    "timeout",
    "timed out",
    "temporarily unavailable",
    "connection",
    "too many requests",
    "rate limit",
    "429",
    "502",
    "503",
    "504",
    "header not found",
    "missing trie node",
)


@dataclass(frozen=True)
class SepoliaConfig:
    rpc_url: str
    contract_address: str
    chain_id: int = SEPOLIA_CHAIN_ID
    private_key: str | None = None
    required_confirmations: int = DEFAULT_REQUIRED_CONFIRMATIONS
    gas_limit: int = DEFAULT_GAS_LIMIT
    rpc_timeout_seconds: int = DEFAULT_RPC_TIMEOUT_SECONDS


@dataclass(frozen=True)
class ReconciliationResult:
    action: Literal["confirmed", "pending", "rebroadcast", "failed", "needs_prepare"]
    status: AnchorStatus
    tx_hash: str | None = None


def _normalize_hex_0x(value: bytes | bytearray | str) -> str:
    if isinstance(value, (bytes, bytearray)):
        return "0x" + bytes(value).hex()
    cleaned = value.strip()
    if cleaned.startswith(("0x", "0X")):
        return "0x" + cleaned[2:].lower()
    return "0x" + cleaned.lower()


def _to_bytes(value: bytes | bytearray | str) -> bytes:
    if isinstance(value, (bytes, bytearray)):
        return bytes(value)
    cleaned = value.strip()
    if cleaned.startswith(("0x", "0X")):
        cleaned = cleaned[2:]
    return bytes.fromhex(cleaned)


def _validate_block_id(block_id: int) -> None:
    if not isinstance(block_id, int) or isinstance(block_id, bool) or block_id < 1:
        raise ValueError("block_id must be an integer >= 1")


def _validate_block_hash(block_hash: bytes) -> None:
    if not isinstance(block_hash, bytes) or len(block_hash) != 32:
        raise ValueError("block_hash must be exactly 32 bytes")
    if block_hash == bytes(32):
        raise ValueError("block_hash must not be all-zero")


def _read_secret_file(path: str | Path) -> str:
    value = Path(path).read_text(encoding="utf-8").strip()
    if not value:
        raise ValueError(f"Secret file is empty: {path}")
    return value


def _classify_rpc_error(exc: Exception, context: str) -> Exception:
    if isinstance(
        exc,
        (
            TransientBlockchainError,
            PermanentBlockchainError,
            AnchorConflictError,
            ReadOnlyGatewayError,
            ValueError,
        ),
    ):
        return exc
    if isinstance(exc, (TimeoutError, ConnectionError, OSError, TimeExhausted)):
        return TransientBlockchainError(f"{context}: {exc}")
    if isinstance(exc, ContractLogicError):
        return PermanentBlockchainError(f"{context}: contract reverted ({exc})")

    msg = str(exc).lower()
    if any(marker in msg for marker in _TRANSIENT_RPC_MARKERS):
        return TransientBlockchainError(f"{context}: {exc}")
    if isinstance(exc, Web3RPCError):
        return PermanentBlockchainError(f"{context}: {exc}")
    return TransientBlockchainError(f"{context}: {exc}")


class SepoliaAnchorGateway(RecoverableBlockchainGatewayPort):
    """Recoverable Ethereum/Sepolia adapter for TrustLogAnchor (V2).

    Supports read-only usage (status, last_anchored_id, read_hash, and broadcasting
    already-signed transactions) without requiring the wallet private key.
    """

    def __init__(
        self,
        *,
        web3: Web3,
        contract_address: str,
        chain_id: int = SEPOLIA_CHAIN_ID,
        private_key: str | None = None,
        required_confirmations: int = DEFAULT_REQUIRED_CONFIRMATIONS,
        gas_limit: int = DEFAULT_GAS_LIMIT,
        abi: list[dict[str, Any]] | None = None,
    ) -> None:
        if required_confirmations < 1:
            raise ValueError("required_confirmations must be >= 1")
        if chain_id < 1:
            raise ValueError("chain_id must be >= 1")

        self._w3 = web3
        self._chain_id = int(chain_id)
        self._required_confirmations = int(required_confirmations)
        self._gas_limit = int(gas_limit)
        self._contract_address = Web3.to_checksum_address(contract_address)
        self._abi = abi if abi is not None else TRUSTLOG_ANCHOR_ABI
        self._contract = self._w3.eth.contract(
            address=self._contract_address,
            abi=self._abi,
        )

        self._account = None
        if private_key is not None and private_key.strip():
            normalized_key = private_key.strip()
            if not normalized_key.startswith(("0x", "0X")):
                normalized_key = "0x" + normalized_key
            self._account = Account.from_key(normalized_key)

    @classmethod
    def from_config(cls, config: SepoliaConfig) -> SepoliaAnchorGateway:
        provider = Web3.HTTPProvider(
            config.rpc_url,
            request_kwargs={"timeout": config.rpc_timeout_seconds},
        )
        return cls(
            web3=Web3(provider),
            contract_address=config.contract_address,
            chain_id=config.chain_id,
            private_key=config.private_key,
            required_confirmations=config.required_confirmations,
            gas_limit=config.gas_limit,
        )

    @classmethod
    def from_env(cls, *, read_only: bool = False) -> SepoliaAnchorGateway:
        rpc_url = os.environ.get("SEPOLIA_RPC_URL", "").strip()
        if not rpc_url:
            rpc_file = os.environ.get("SEPOLIA_RPC_URL_FILE", "").strip()
            if rpc_file:
                rpc_url = _read_secret_file(rpc_file)
        contract_address = os.environ.get("TRUSTLOG_CONTRACT_ADDRESS", "").strip()
        if not rpc_url:
            raise ValueError("SEPOLIA_RPC_URL or SEPOLIA_RPC_URL_FILE is required")
        if not contract_address:
            raise ValueError("TRUSTLOG_CONTRACT_ADDRESS is required")

        chain_id = int(os.environ.get("TRUSTLOG_CHAIN_ID", str(SEPOLIA_CHAIN_ID)))
        confirmations = int(
            os.environ.get(
                "TRUSTLOG_REQUIRED_CONFIRMATIONS",
                str(DEFAULT_REQUIRED_CONFIRMATIONS),
            )
        )

        private_key: str | None = None
        if not read_only:
            direct = os.environ.get("SEPOLIA_PRIVATE_KEY", "").strip()
            key_file = os.environ.get("SEPOLIA_PRIVATE_KEY_FILE", "").strip()
            if direct:
                private_key = direct
            elif key_file:
                private_key = _read_secret_file(key_file)

        return cls.from_config(
            SepoliaConfig(
                rpc_url=rpc_url,
                contract_address=contract_address,
                chain_id=chain_id,
                private_key=private_key,
                required_confirmations=confirmations,
            )
        )

    @property
    def chain_id(self) -> int:
        return self._chain_id

    @property
    def contract_address(self) -> str:
        return self._contract_address

    @property
    def wallet_address(self) -> str | None:
        return self._account.address if self._account is not None else None

    @property
    def required_confirmations(self) -> int:
        return self._required_confirmations

    def verify_environment(self) -> dict[str, Any]:
        """Check RPC chain ID, contract bytecode, and (if configured) wallet balance/writer."""
        try:
            actual_chain_id = int(self._w3.eth.chain_id)
        except Exception as exc:
            raise _classify_rpc_error(exc, "Failed to read chain ID") from exc

        if actual_chain_id != self._chain_id:
            raise PermanentBlockchainError(
                f"Chain ID mismatch: expected {self._chain_id}, got {actual_chain_id}"
            )

        try:
            bytecode = bytes(self._w3.eth.get_code(self._contract_address))
        except Exception as exc:
            raise _classify_rpc_error(exc, "Failed to read contract bytecode") from exc

        if not bytecode:
            raise PermanentBlockchainError(
                f"No contract bytecode deployed at {self._contract_address}"
            )

        last_id = self.last_anchored_id()
        info: dict[str, Any] = {
            "chain_id": actual_chain_id,
            "contract_address": self._contract_address,
            "bytecode_length": len(bytecode),
            "last_anchored_id": last_id,
        }

        try:
            info["authorized_writer"] = Web3.to_checksum_address(
                self._contract.functions.authorizedWriter().call()
            )
        except Exception:
            info["authorized_writer"] = None

        if self._account is not None:
            try:
                balance = int(self._w3.eth.get_balance(self._account.address))
            except Exception as exc:
                raise _classify_rpc_error(exc, "Failed to read wallet balance") from exc
            info["wallet_address"] = self._account.address
            info["wallet_balance_wei"] = balance

        return info

    def _check_chain_id(self) -> None:
        try:
            actual_chain_id = int(self._w3.eth.chain_id)
        except Exception as exc:
            raise _classify_rpc_error(exc, "Failed to read chain ID") from exc
        if actual_chain_id != self._chain_id:
            raise PermanentBlockchainError(
                f"Chain ID mismatch: expected {self._chain_id}, got {actual_chain_id}"
            )

    def _build_fee_params(self) -> dict[str, int]:
        try:
            latest_block = self._w3.eth.get_block("latest")
            base_fee = latest_block.get("baseFeePerGas") if latest_block else None
        except Exception:
            base_fee = None

        if base_fee is not None:
            try:
                priority_fee = int(self._w3.eth.max_priority_fee)
            except Exception:
                priority_fee = Web3.to_wei(1, "gwei")
            priority_fee = max(priority_fee, Web3.to_wei(1, "gwei"))
            max_fee = int(base_fee) * 2 + priority_fee
            return {
                "maxFeePerGas": max_fee,
                "maxPriorityFeePerGas": priority_fee,
            }

        try:
            gas_price = int(self._w3.eth.gas_price)
        except Exception as exc:
            raise _classify_rpc_error(exc, "Failed to read gas price") from exc
        return {"gasPrice": gas_price}

    def prepare(self, block_id: int, block_hash: bytes) -> PreparedTx:
        _validate_block_id(block_id)
        _validate_block_hash(block_hash)

        if self._account is None:
            raise ReadOnlyGatewayError(
                "Cannot prepare or sign transaction without a configured wallet private key"
            )

        self._check_chain_id()

        existing = self.read_hash(block_id)
        if existing is not None and existing != block_hash:
            raise AnchorConflictError(
                f"Block {block_id} is already anchored on-chain with a different hash "
                f"(on-chain={existing.hex()}, expected={block_hash.hex()})"
            )

        try:
            nonce = int(
                self._w3.eth.get_transaction_count(self._account.address, "pending")
            )
            fee_params = self._build_fee_params()
            fn_call = self._contract.functions.anchorBlock(block_id, block_hash)

            tx_base: dict[str, Any] = {
                "from": self._account.address,
                "chainId": self._chain_id,
                "nonce": nonce,
                **fee_params,
            }
            try:
                estimated = int(fn_call.estimate_gas({"from": self._account.address}))
                tx_base["gas"] = max(int(estimated * 1.25), self._gas_limit)
            except ContractLogicError as exc:
                raise PermanentBlockchainError(
                    f"Gas estimation reverted for block {block_id}: {exc}"
                ) from exc
            except Exception:
                tx_base["gas"] = self._gas_limit

            tx_payload = fn_call.build_transaction(tx_base)
            signed = self._account.sign_transaction(tx_payload)
        except (
            TransientBlockchainError,
            PermanentBlockchainError,
            AnchorConflictError,
            ReadOnlyGatewayError,
            ValueError,
        ):
            raise
        except Exception as exc:
            raise _classify_rpc_error(
                exc, f"Failed to prepare anchor transaction for block {block_id}"
            ) from exc

        raw_tx = bytes(
            getattr(signed, "raw_transaction", None)
            or getattr(signed, "rawTransaction")
        )
        tx_hash = _normalize_hex_0x(bytes(signed.hash))

        return PreparedTx(
            chain_id=self._chain_id,
            contract=self._contract_address,
            nonce=nonce,
            tx_hash=tx_hash,
            raw_tx=raw_tx,
        )

    def broadcast(self, attempt: PreparedTx) -> str:
        if attempt.chain_id != self._chain_id:
            raise PermanentBlockchainError(
                f"PreparedTx chain_id {attempt.chain_id} does not match gateway chain_id {self._chain_id}"
            )
        if attempt.contract.lower() != self._contract_address.lower():
            raise PermanentBlockchainError(
                f"PreparedTx contract {attempt.contract} does not match gateway contract {self._contract_address}"
            )
        if not attempt.raw_tx:
            raise ValueError("PreparedTx.raw_tx must not be empty")

        expected_tx_hash = _normalize_hex_0x(attempt.tx_hash)

        try:
            sent_hash = self._w3.eth.send_raw_transaction(attempt.raw_tx)
            return _normalize_hex_0x(bytes(sent_hash))
        except Exception as exc:
            msg = str(exc).lower()
            if any(marker in msg for marker in _ALREADY_KNOWN_MARKERS):
                return expected_tx_hash
            if any(marker in msg for marker in _NONCE_TOO_LOW_MARKERS):
                if self._transaction_exists_on_node(expected_tx_hash):
                    return expected_tx_hash
                raise PermanentBlockchainError(
                    f"Broadcast rejected with nonce too low and tx {expected_tx_hash} not found: {exc}"
                ) from exc
            raise _classify_rpc_error(
                exc, f"Failed to broadcast transaction {expected_tx_hash}"
            ) from exc

    def _transaction_exists_on_node(self, tx_hash: str) -> bool:
        try:
            receipt = self._w3.eth.get_transaction_receipt(tx_hash)
            if receipt is not None:
                return True
        except TransactionNotFound:
            pass
        except Exception:
            pass

        try:
            tx = self._w3.eth.get_transaction(tx_hash)
            return tx is not None
        except TransactionNotFound:
            return False
        except Exception:
            return False

    def _extract_anchor_from_receipt(
        self, receipt: Any, tx_hash: str
    ) -> tuple[int, bytes] | None:
        logs = receipt.get("logs", []) if isinstance(receipt, dict) or hasattr(receipt, "get") else []
        for log in logs:
            address = log.get("address")
            if not address or str(address).lower() != self._contract_address.lower():
                continue
            topics = log.get("topics", [])
            if len(topics) >= 3 and _to_bytes(topics[0]) == BLOCK_ANCHORED_TOPIC:
                block_id = int.from_bytes(_to_bytes(topics[1]), "big")
                block_hash = _to_bytes(topics[2])
                if len(block_hash) == 32:
                    return block_id, block_hash

        # Fallback: decode function input from the transaction itself
        try:
            tx = self._w3.eth.get_transaction(tx_hash)
        except TransactionNotFound:
            return None
        except Exception as exc:
            raise _classify_rpc_error(
                exc, f"Failed to fetch transaction {tx_hash} for input verification"
            ) from exc

        if not tx:
            return None
        tx_to = tx.get("to")
        if not tx_to or str(tx_to).lower() != self._contract_address.lower():
            return None

        tx_input = tx.get("input") or tx.get("data")
        if not tx_input:
            return None
        try:
            fn_obj, params = self._contract.decode_function_input(tx_input)
        except Exception:
            return None
        if getattr(fn_obj, "fn_name", None) != "anchorBlock":
            return None
        block_id = int(params["blockId"])
        block_hash = _to_bytes(params["blockHash"])
        if len(block_hash) != 32:
            return None
        return block_id, block_hash

    def status(self, tx_hash: str) -> AnchorStatus:
        normalized_tx_hash = _normalize_hex_0x(tx_hash)

        try:
            receipt = self._w3.eth.get_transaction_receipt(normalized_tx_hash)
        except TransactionNotFound:
            return AnchorStatus.PENDING
        except Exception as exc:
            raise _classify_rpc_error(
                exc, f"Failed to fetch receipt for {normalized_tx_hash}"
            ) from exc

        if receipt is None:
            return AnchorStatus.PENDING

        receipt_status = receipt.get("status")
        if receipt_status == 0:
            return AnchorStatus.FAILED
        if receipt_status != 1:
            return AnchorStatus.PENDING

        receipt_block_number = receipt.get("blockNumber")
        receipt_block_hash = receipt.get("blockHash")
        if receipt_block_number is None or receipt_block_hash is None:
            return AnchorStatus.PENDING

        try:
            latest_block_number = int(self._w3.eth.block_number)
        except Exception as exc:
            raise _classify_rpc_error(exc, "Failed to read latest block number") from exc

        confirmations = latest_block_number - int(receipt_block_number) + 1
        if confirmations < self._required_confirmations:
            return AnchorStatus.PENDING

        # Re-check canonical block hash at the receipt's block number (reorg protection)
        try:
            canonical_block = self._w3.eth.get_block(int(receipt_block_number))
        except BlockNotFound:
            return AnchorStatus.PENDING
        except Exception as exc:
            raise _classify_rpc_error(
                exc, f"Failed to fetch block {receipt_block_number} for reorg check"
            ) from exc

        if canonical_block is None or canonical_block.get("hash") is None:
            return AnchorStatus.PENDING

        if _to_bytes(canonical_block["hash"]) != _to_bytes(receipt_block_hash):
            return AnchorStatus.PENDING

        # Verify contract storage matches the anchored block ID and hash from the receipt
        anchored = self._extract_anchor_from_receipt(receipt, normalized_tx_hash)
        if anchored is None:
            raise PermanentBlockchainError(
                f"Receipt for {normalized_tx_hash} does not match a TrustLogAnchor.anchorBlock call"
            )

        block_id, expected_hash = anchored
        on_chain_last_id = self.last_anchored_id()
        on_chain_hash = self.read_hash(block_id)

        if on_chain_hash is None or on_chain_last_id < block_id:
            return AnchorStatus.PENDING

        if on_chain_hash != expected_hash:
            raise AnchorConflictError(
                f"Contract hash mismatch for block {block_id}: "
                f"on-chain={on_chain_hash.hex()}, receipt={expected_hash.hex()}"
            )

        return AnchorStatus.CONFIRMED

    def last_anchored_id(self) -> int:
        try:
            return int(self._contract.functions.lastAnchoredId().call())
        except Exception as exc:
            raise _classify_rpc_error(exc, "Failed to read lastAnchoredId") from exc

    def read_hash(self, block_id: int) -> bytes | None:
        if not isinstance(block_id, int) or isinstance(block_id, bool) or block_id < 1:
            return None
        try:
            raw = self._contract.functions.readHash(block_id).call()
        except Exception as exc:
            raise _classify_rpc_error(
                exc, f"Failed to read on-chain hash for block {block_id}"
            ) from exc

        digest = _to_bytes(raw)
        if len(digest) != 32:
            raise PermanentBlockchainError(
                f"Contract returned invalid hash length {len(digest)} for block {block_id}"
            )
        if digest == bytes(32):
            return None
        return digest

    def reconcile(
        self,
        block_id: int,
        block_hash: bytes,
        attempt: PreparedTx | None = None,
    ) -> ReconciliationResult:
        """Reconcile an in-flight or interrupted anchor operation after timeout or restart.

        Checks on-chain contract state first to detect hash conflicts or already-finalized
        anchors, then inspects the existing PreparedTx receipt before rebroadcasting the
        exact same raw signed transaction only if absent from the node.
        """
        _validate_block_id(block_id)
        _validate_block_hash(block_hash)

        on_chain_hash = self.read_hash(block_id)
        if on_chain_hash is not None:
            if on_chain_hash != block_hash:
                raise AnchorConflictError(
                    f"On-chain hash conflict for block {block_id}: "
                    f"on-chain={on_chain_hash.hex()}, expected={block_hash.hex()}"
                )
            if attempt is not None:
                tx_status = self.status(attempt.tx_hash)
                if tx_status == AnchorStatus.CONFIRMED:
                    return ReconciliationResult(
                        action="confirmed",
                        status=AnchorStatus.CONFIRMED,
                        tx_hash=_normalize_hex_0x(attempt.tx_hash),
                    )
                if tx_status == AnchorStatus.PENDING:
                    return ReconciliationResult(
                        action="pending",
                        status=AnchorStatus.PENDING,
                        tx_hash=_normalize_hex_0x(attempt.tx_hash),
                    )
            if self.last_anchored_id() >= block_id:
                return ReconciliationResult(
                    action="confirmed",
                    status=AnchorStatus.CONFIRMED,
                    tx_hash=_normalize_hex_0x(attempt.tx_hash) if attempt else None,
                )

        if attempt is None:
            return ReconciliationResult(
                action="needs_prepare",
                status=AnchorStatus.PENDING,
                tx_hash=None,
            )

        normalized_tx_hash = _normalize_hex_0x(attempt.tx_hash)
        tx_status = self.status(normalized_tx_hash)
        if tx_status == AnchorStatus.CONFIRMED:
            return ReconciliationResult(
                action="confirmed",
                status=AnchorStatus.CONFIRMED,
                tx_hash=normalized_tx_hash,
            )
        if tx_status == AnchorStatus.FAILED:
            return ReconciliationResult(
                action="failed",
                status=AnchorStatus.FAILED,
                tx_hash=normalized_tx_hash,
            )

        if self._transaction_exists_on_node(normalized_tx_hash):
            return ReconciliationResult(
                action="pending",
                status=AnchorStatus.PENDING,
                tx_hash=normalized_tx_hash,
            )

        rebroadcast_hash = self.broadcast(attempt)
        return ReconciliationResult(
            action="rebroadcast",
            status=AnchorStatus.PENDING,
            tx_hash=rebroadcast_hash,
        )
