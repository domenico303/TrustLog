from __future__ import annotations

from dataclasses import dataclass, field
import os
from typing import Any

from eth_abi import decode as abi_decode
from eth_abi import encode as abi_encode
from eth_utils import keccak
import pytest
from web3 import Web3
from web3.providers import BaseProvider

from app.adapters.blockchain.sepolia import SEPOLIA_CHAIN_ID
from app.adapters.blockchain.v3_reader import (
    ChainViewInconclusiveError,
    SepoliaChainReader,
    build_chain_reader,
)
from app.application.ports.v3 import ChainReader, ChainView

DEMO_CONTRACT_ADDRESS = Web3.to_checksum_address(
    "0x320b9aF38c66a9c10C103d11Df464964150cBe15"
)
DEMO_BLOCK1_HASH = bytes.fromhex(
    "a7f77a19746b6e9240b26b62c2b37a9cc962e4e2ed8e89401c54a099928427f0"
)

SEL_CONTRACT_VERSION = keccak(text="CONTRACT_VERSION()")[:4]
SEL_LAST_ANCHORED_ID = keccak(text="lastAnchoredId()")[:4]
SEL_READ_HASH = keccak(text="readHash(uint256)")[:4]


@dataclass
class HeightState:
    block_hash: str
    last_id: int
    hashes: dict[int, bytes] = field(default_factory=dict)
    bytecode: bytes = b"\x60\x80\x60\x40"
    version: str = "2.0.0"
    pruned: bool = False


class DeterministicArchiveProvider(BaseProvider):
    """Historical block-aware JSON-RPC provider for deterministic ChainReader tests."""

    def __init__(
        self,
        *,
        chain_id: int = SEPOLIA_CHAIN_ID,
        contract_address: str = DEMO_CONTRACT_ADDRESS,
    ) -> None:
        super().__init__()
        self.chain_id = chain_id
        self.contract_address = Web3.to_checksum_address(contract_address)
        self.head = 0
        self.states: dict[int, HeightState] = {}
        self.methods_called: list[str] = []
        self.fail_next_method: tuple[str, Exception] | None = None
        self.reorg_after_call_height: int | None = None

    def add_block(
        self,
        height: int,
        *,
        last_id: int,
        hashes: dict[int, bytes],
        salt: str = "",
        bytecode: bytes = b"\x60\x80\x60\x40",
        version: str = "2.0.0",
        pruned: bool = False,
    ) -> HeightState:
        block_hash = "0x" + keccak(f"h-{height}-{salt}".encode()).hex()
        state = HeightState(
            block_hash=block_hash,
            last_id=last_id,
            hashes=dict(hashes),
            bytecode=bytecode,
            version=version,
            pruned=pruned,
        )
        self.states[height] = state
        self.head = max(self.head, height)
        return state

    def reorg(self, height: int, *, salt: str = "fork") -> str:
        st = self.states[height]
        st.block_hash = "0x" + keccak(f"h-{height}-{salt}".encode()).hex()
        return st.block_hash

    def _resolve_height(self, tag: Any) -> int:
        if tag in ("latest", "pending", None):
            return self.head
        if isinstance(tag, int):
            return tag
        return int(str(tag), 16)

    def make_request(self, method: str, params: Any) -> dict[str, Any]:
        self.methods_called.append(method)

        if self.fail_next_method and self.fail_next_method[0] == method:
            _, exc = self.fail_next_method
            self.fail_next_method = None
            raise exc

        if method == "eth_chainId":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(self.chain_id)}

        if method == "eth_blockNumber":
            return {"jsonrpc": "2.0", "id": 1, "result": hex(self.head)}

        if method == "eth_getBlockByNumber":
            height = self._resolve_height(params[0])
            st = self.states.get(height)
            if st is None:
                return {"jsonrpc": "2.0", "id": 1, "result": None}
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "result": {
                    "number": hex(height),
                    "hash": st.block_hash,
                    "parentHash": "0x" + ("00" * 32),
                    "timestamp": hex(1_764_600_000 + height * 12),
                    "transactions": [],
                },
            }

        if method == "eth_getCode":
            addr = Web3.to_checksum_address(params[0])
            height = self._resolve_height(params[1] if len(params) > 1 else "latest")
            st = self.states.get(height)
            if st is None or st.pruned:
                return {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {"code": -32000, "message": "missing trie node"},
                }
            code = st.bytecode if addr == self.contract_address else b""
            return {"jsonrpc": "2.0", "id": 1, "result": "0x" + code.hex()}

        if method == "eth_call":
            call_obj = params[0]
            height = self._resolve_height(params[1] if len(params) > 1 else "latest")
            st = self.states.get(height)
            if st is None or st.pruned:
                return {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "error": {"code": -32000, "message": "missing trie node"},
                }
            data_hex = call_obj.get("data") or call_obj.get("input") or "0x"
            raw = bytes.fromhex(data_hex[2:])
            selector = raw[:4]

            if self.reorg_after_call_height == height and selector == SEL_READ_HASH:
                self.reorg(height, salt="mid-read-reorg")
                self.reorg_after_call_height = None

            if selector == SEL_CONTRACT_VERSION:
                return {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": "0x" + abi_encode(["string"], [st.version]).hex(),
                }
            if selector == SEL_LAST_ANCHORED_ID:
                return {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": "0x" + abi_encode(["uint256"], [st.last_id]).hex(),
                }
            if selector == SEL_READ_HASH:
                (block_id,) = abi_decode(["uint256"], raw[4:])
                digest = st.hashes.get(int(block_id), bytes(32))
                return {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "result": "0x" + abi_encode(["bytes32"], [digest]).hex(),
                }
            return {
                "jsonrpc": "2.0",
                "id": 1,
                "error": {"code": -32000, "message": "execution reverted"},
            }

        raise AssertionError(f"Unexpected RPC call in read-only ChainReader: {method}")


def make_reader(
    provider: DeterministicArchiveProvider,
    *,
    chain_id: int = SEPOLIA_CHAIN_ID,
    confirmations: int = 2,
    expected_version: str = "2.0.0",
) -> SepoliaChainReader:
    return SepoliaChainReader(
        web3=Web3(provider),
        contract_address=DEMO_CONTRACT_ADDRESS,
        chain_id=chain_id,
        required_confirmations=confirmations,
        expected_version=expected_version,
    )


def test_snapshot_pins_head_minus_one_and_repeatable_reads_survive_head_advance() -> None:
    provider = DeterministicArchiveProvider()
    h1 = b"\x11" * 32
    h2 = b"\x22" * 32
    h3 = b"\x33" * 32

    st_100 = provider.add_block(100, last_id=2, hashes={1: h1, 2: h2})
    # Unconfirmed head block 101 already has block 3, but with 2 confirmations
    # snapshot() must pin H = head - 1 = 100.
    provider.add_block(101, last_id=3, hashes={1: h1, 2: h2, 3: h3})

    reader: ChainReader = make_reader(provider)
    view = reader.snapshot()

    assert view == ChainView(
        chain_id=SEPOLIA_CHAIN_ID,
        contract=DEMO_CONTRACT_ADDRESS,
        height=100,
        block_ref=st_100.block_hash,
        last_id=2,
    )

    # Even after chain advances to 102 with block 3 confirmed at head,
    # reads against `view` stay pinned to height 100 and remain repeatable.
    provider.add_block(102, last_id=3, hashes={1: h1, 2: h2, 3: h3})

    assert reader.hash_at(view, 1) == h1
    assert reader.hash_at(view, 2) == h2
    assert reader.hash_at(view, 3) is None
    assert reader.hash_at(view, 0) is None
    assert "eth_sendRawTransaction" not in provider.methods_called


def test_reorg_between_snapshot_and_hash_at_raises_inconclusive() -> None:
    provider = DeterministicArchiveProvider()
    provider.add_block(50, last_id=1, hashes={1: b"\x11" * 32})
    provider.add_block(51, last_id=1, hashes={1: b"\x11" * 32})

    reader = make_reader(provider)
    view = reader.snapshot()
    assert view.height == 50

    provider.reorg(50, salt="reorged-block")
    with pytest.raises(ChainViewInconclusiveError, match="changed"):
        reader.hash_at(view, 1)


def test_reorg_during_hash_at_call_raises_inconclusive() -> None:
    provider = DeterministicArchiveProvider()
    provider.add_block(50, last_id=1, hashes={1: b"\x11" * 32})
    provider.add_block(51, last_id=1, hashes={1: b"\x11" * 32})

    reader = make_reader(provider)
    view = reader.snapshot()

    provider.reorg_after_call_height = 50
    with pytest.raises(ChainViewInconclusiveError, match="changed"):
        reader.hash_at(view, 1)


def test_pruned_historical_state_or_rpc_timeout_is_inconclusive() -> None:
    provider = DeterministicArchiveProvider()
    provider.add_block(80, last_id=1, hashes={1: b"\x11" * 32}, pruned=True)
    provider.add_block(81, last_id=1, hashes={1: b"\x11" * 32})

    reader = make_reader(provider)
    with pytest.raises(ChainViewInconclusiveError, match="missing trie node"):
        reader.snapshot()

    provider2 = DeterministicArchiveProvider()
    provider2.add_block(80, last_id=1, hashes={1: b"\x11" * 32})
    provider2.add_block(81, last_id=1, hashes={1: b"\x11" * 32})
    reader2 = make_reader(provider2)
    view = reader2.snapshot()

    provider2.fail_next_method = ("eth_call", TimeoutError("RPC timed out"))
    with pytest.raises(ChainViewInconclusiveError, match="timed out"):
        reader2.hash_at(view, 1)


def test_wrong_chain_id_missing_bytecode_or_wrong_version_is_inconclusive() -> None:
    wrong_chain = DeterministicArchiveProvider(chain_id=1)
    wrong_chain.add_block(10, last_id=0, hashes={})
    wrong_chain.add_block(11, last_id=0, hashes={})
    with pytest.raises(ChainViewInconclusiveError, match="chain_id mismatch"):
        make_reader(wrong_chain).snapshot()

    no_code = DeterministicArchiveProvider()
    no_code.add_block(10, last_id=0, hashes={}, bytecode=b"")
    no_code.add_block(11, last_id=0, hashes={}, bytecode=b"")
    with pytest.raises(ChainViewInconclusiveError, match="no contract bytecode"):
        make_reader(no_code).snapshot()

    bad_ver = DeterministicArchiveProvider()
    bad_ver.add_block(10, last_id=0, hashes={}, version="1.0.0")
    bad_ver.add_block(11, last_id=0, hashes={}, version="1.0.0")
    with pytest.raises(ChainViewInconclusiveError, match="version mismatch"):
        make_reader(bad_ver).snapshot()


def test_build_chain_reader_does_no_startup_rpc_and_degrades_when_unconfigured(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    for var in (
        "SEPOLIA_RPC_URL",
        "SEPOLIA_RPC_URL_FILE",
        "TRUSTLOG_CONTRACT_ADDRESS",
        "SEPOLIA_PRIVATE_KEY",
        "SEPOLIA_PRIVATE_KEY_FILE",
    ):
        monkeypatch.delenv(var, raising=False)

    degraded = build_chain_reader()
    with pytest.raises(ChainViewInconclusiveError):
        degraded.snapshot()

    # Configured with an unreachable endpoint: construction must still succeed without I/O.
    monkeypatch.setenv("SEPOLIA_RPC_URL", "http://127.0.0.1:1")
    monkeypatch.setenv("TRUSTLOG_CONTRACT_ADDRESS", DEMO_CONTRACT_ADDRESS)
    reader = build_chain_reader()
    assert isinstance(reader, SepoliaChainReader)
    assert reader.chain_id == SEPOLIA_CHAIN_ID
    assert reader.contract_address == DEMO_CONTRACT_ADDRESS
    assert not hasattr(reader, "prepare")
    assert not hasattr(reader, "broadcast")


@pytest.mark.skipif(
    os.environ.get("TRUSTLOG_RUN_V3_SEPOLIA_DEMO") != "1",
    reason=(
        "Voluntary live read-only check on the V2 demo contract disabled. "
        "Set TRUSTLOG_RUN_V3_SEPOLIA_DEMO=1 and SEPOLIA_RPC_URL (or SEPOLIA_RPC_URL_FILE) to run."
    ),
)
def test_live_v3_reader_on_demo_contract(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TRUSTLOG_CONTRACT_ADDRESS", DEMO_CONTRACT_ADDRESS)
    reader = build_chain_reader()
    view = reader.snapshot()

    assert view.chain_id == SEPOLIA_CHAIN_ID
    assert view.contract == DEMO_CONTRACT_ADDRESS
    assert view.last_id >= 1
    assert view.block_ref.startswith("0x") and len(view.block_ref) == 66

    block1_hash = reader.hash_at(view, 1)
    assert block1_hash == DEMO_BLOCK1_HASH
    print(
        f"\nV3_DEMO_READER_VIEW height={view.height} block_ref={view.block_ref} "
        f"last_id={view.last_id} block1_hash=0x{block1_hash.hex()}"
    )
