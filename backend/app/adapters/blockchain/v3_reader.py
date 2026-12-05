"""Read-only verifiable on-chain reader for TrustLog Chain V3 (L3 audit).

Exposes ``SepoliaChainReader`` (implementing ``app.application.ports.v3.ChainReader``)
and the zero-argument factory ``build_chain_reader()`` wired by the V3 composition root.

Design guarantees:
* Strictly read-only: never loads, accepts, or touches any wallet private key, and
  never issues state-mutating RPC calls.
* Pinned snapshot view: with ``required_confirmations`` (default 2), selects
  ``height = head - (required_confirmations - 1)`` (i.e. ``head - 1``), pins the
  Ethereum block hash ``block_ref`` at that height, and reads ``lastAnchoredId`` and
  ``readHash(block_id)`` at the exact same historical ``block_identifier=height``.
* Reorg / pruned-state safety: re-checks ``block_ref`` at ``view.height`` before and
  after reads; any reference drift, missing historical state, version/code mismatch,
  or RPC error raises ``ChainViewInconclusiveError`` (subclass of
  ``TransientBlockchainError``) so the caller records L3 as ``inconclusive`` without
  confusing unavailability with a hash mismatch.
* Zero RPC I/O on startup: ``build_chain_reader()`` never performs network calls at
  bootstrap and returns a degraded reader if configuration is missing/invalid.
"""

from __future__ import annotations

import os
from typing import Any

from web3 import Web3
from web3.exceptions import BlockNotFound, ContractLogicError

from app.adapters.blockchain.sepolia import (
    DEFAULT_REQUIRED_CONFIRMATIONS,
    DEFAULT_RPC_TIMEOUT_SECONDS,
    SEPOLIA_CHAIN_ID,
    TRUSTLOG_ANCHOR_ABI,
    _normalize_hex_0x,
    _read_secret_file,
    _to_bytes,
)
from app.application.ports.blockchain_gateway import TransientBlockchainError
from app.application.ports.v3 import ChainReader, ChainView

DEFAULT_CONTRACT_VERSION = "2.0.0"


class ChainViewInconclusiveError(TransientBlockchainError):
    """Raised when an on-chain audit view cannot be established or verified reliably."""


class _DegradedChainReader:
    """Fallback ChainReader returned when V3 reader config is absent at startup.

    Allows login, local consultation, and partial L1/L2 audits to keep working even
    when RPC settings are not configured; any L3 read reports an inconclusive view.
    """

    def __init__(self, reason: str) -> None:
        self._reason = reason

    @property
    def reason(self) -> str:
        return self._reason

    def snapshot(self) -> ChainView:
        raise ChainViewInconclusiveError(f"chain reader unavailable: {self._reason}")

    def hash_at(self, view: ChainView, block_id: int) -> bytes | None:
        raise ChainViewInconclusiveError(f"chain reader unavailable: {self._reason}")


class SepoliaChainReader:
    """Read-only ChainReader pinned to a confirmed Ethereum block height."""

    def __init__(
        self,
        *,
        web3: Web3,
        contract_address: str,
        chain_id: int = SEPOLIA_CHAIN_ID,
        required_confirmations: int = DEFAULT_REQUIRED_CONFIRMATIONS,
        expected_version: str = DEFAULT_CONTRACT_VERSION,
        abi: list[dict[str, Any]] | None = None,
    ) -> None:
        if required_confirmations < 1:
            raise ValueError("required_confirmations must be >= 1")
        if chain_id < 1:
            raise ValueError("chain_id must be >= 1")
        if not expected_version or not expected_version.strip():
            raise ValueError("expected_version must not be empty")

        self._w3 = web3
        self._chain_id = int(chain_id)
        self._required_confirmations = int(required_confirmations)
        self._expected_version = expected_version.strip()
        self._contract_address = Web3.to_checksum_address(contract_address)
        self._abi = abi if abi is not None else TRUSTLOG_ANCHOR_ABI
        self._contract = self._w3.eth.contract(
            address=self._contract_address,
            abi=self._abi,
        )

    @property
    def chain_id(self) -> int:
        return self._chain_id

    @property
    def contract_address(self) -> str:
        return self._contract_address

    @property
    def required_confirmations(self) -> int:
        return self._required_confirmations

    @property
    def expected_version(self) -> str:
        return self._expected_version

    def _read_block_ref(self, height: int) -> str:
        try:
            block = self._w3.eth.get_block(height)
        except BlockNotFound as exc:
            raise ChainViewInconclusiveError(
                f"reference block {height} not found"
            ) from exc
        except Exception as exc:
            raise ChainViewInconclusiveError(
                f"failed to fetch reference block {height}: {exc}"
            ) from exc

        if block is None or block.get("hash") is None:
            raise ChainViewInconclusiveError(
                f"reference block {height} has no canonical hash"
            )
        return _normalize_hex_0x(block["hash"])

    def _assert_view_stable(self, height: int, expected_ref: str) -> None:
        current_ref = self._read_block_ref(height)
        if current_ref.lower() != expected_ref.lower():
            raise ChainViewInconclusiveError(
                f"reference block {height} changed from {expected_ref} to {current_ref}"
            )

    def _verify_chain_and_contract_at(self, height: int) -> None:
        try:
            actual_chain_id = int(self._w3.eth.chain_id)
        except Exception as exc:
            raise ChainViewInconclusiveError(f"failed to read chain_id: {exc}") from exc

        if actual_chain_id != self._chain_id:
            raise ChainViewInconclusiveError(
                f"chain_id mismatch: expected {self._chain_id}, got {actual_chain_id}"
            )

        try:
            code = bytes(
                self._w3.eth.get_code(self._contract_address, block_identifier=height)
            )
        except Exception as exc:
            raise ChainViewInconclusiveError(
                f"failed to read contract bytecode at height {height}: {exc}"
            ) from exc

        if not code:
            raise ChainViewInconclusiveError(
                f"no contract bytecode at {self._contract_address} at height {height}"
            )

        try:
            version = str(
                self._contract.functions.CONTRACT_VERSION().call(
                    block_identifier=height
                )
            )
        except (ContractLogicError, Exception) as exc:
            raise ChainViewInconclusiveError(
                f"failed to read CONTRACT_VERSION at height {height}: {exc}"
            ) from exc

        if version != self._expected_version:
            raise ChainViewInconclusiveError(
                f"contract version mismatch: expected {self._expected_version!r}, got {version!r}"
            )

    def snapshot(self) -> ChainView:
        """Capture an immutable confirmed view at H = head - (confirmations - 1)."""
        try:
            head = int(self._w3.eth.block_number)
        except Exception as exc:
            raise ChainViewInconclusiveError(f"failed to read head block: {exc}") from exc

        height = head - (self._required_confirmations - 1)
        if height < 0:
            raise ChainViewInconclusiveError(
                f"chain head {head} is below required confirmations {self._required_confirmations}"
            )

        block_ref = self._read_block_ref(height)
        self._verify_chain_and_contract_at(height)

        try:
            last_id = int(
                self._contract.functions.lastAnchoredId().call(
                    block_identifier=height
                )
            )
        except Exception as exc:
            raise ChainViewInconclusiveError(
                f"failed to read lastAnchoredId at height {height}: {exc}"
            ) from exc

        if last_id < 0:
            raise ChainViewInconclusiveError(
                f"invalid negative lastAnchoredId {last_id} at height {height}"
            )

        # Re-check block hash after state reads to detect a reorg mid-snapshot.
        self._assert_view_stable(height, block_ref)

        return ChainView(
            chain_id=self._chain_id,
            contract=self._contract_address,
            height=height,
            block_ref=block_ref,
            last_id=last_id,
        )

    def hash_at(self, view: ChainView, block_id: int) -> bytes | None:
        """Read the 32-byte block hash at ``view.height``, validating ``view.block_ref``."""
        if view.chain_id != self._chain_id:
            raise ChainViewInconclusiveError(
                f"ChainView chain_id {view.chain_id} does not match reader chain_id {self._chain_id}"
            )
        if view.contract.lower() != self._contract_address.lower():
            raise ChainViewInconclusiveError(
                f"ChainView contract {view.contract} does not match reader contract {self._contract_address}"
            )
        if view.height < 0:
            raise ChainViewInconclusiveError(f"invalid ChainView height {view.height}")

        if not isinstance(block_id, int) or isinstance(block_id, bool) or block_id < 1:
            return None

        self._assert_view_stable(view.height, view.block_ref)

        try:
            raw = self._contract.functions.readHash(block_id).call(
                block_identifier=view.height
            )
        except Exception as exc:
            raise ChainViewInconclusiveError(
                f"failed to read hash for block {block_id} at height {view.height}: {exc}"
            ) from exc

        # Re-check canonical block hash after eth_call so a mid-read reorg cannot slip through.
        self._assert_view_stable(view.height, view.block_ref)

        digest = _to_bytes(raw)
        if len(digest) != 32:
            raise ChainViewInconclusiveError(
                f"invalid hash length {len(digest)} returned for block {block_id}"
            )
        if digest == bytes(32):
            return None
        return digest


def build_chain_reader() -> ChainReader:
    """Zero-argument V3 factory reusing V2 read-only Sepolia environment variables.

    Performs no RPC I/O at startup. If required settings are missing or invalid,
    returns a degraded ChainReader whose calls raise ``ChainViewInconclusiveError``
    so the backend remains operational for local consultation and partial audits.
    """
    try:
        rpc_url = os.environ.get("SEPOLIA_RPC_URL", "").strip()
        if not rpc_url:
            rpc_file = os.environ.get("SEPOLIA_RPC_URL_FILE", "").strip()
            if rpc_file:
                rpc_url = _read_secret_file(rpc_file)
        contract_address = os.environ.get("TRUSTLOG_CONTRACT_ADDRESS", "").strip()
        if not rpc_url:
            return _DegradedChainReader("SEPOLIA_RPC_URL or SEPOLIA_RPC_URL_FILE is not set")
        if not contract_address:
            return _DegradedChainReader("TRUSTLOG_CONTRACT_ADDRESS is not set")

        chain_id = int(os.environ.get("TRUSTLOG_CHAIN_ID", str(SEPOLIA_CHAIN_ID)))
        confirmations = int(
            os.environ.get(
                "TRUSTLOG_REQUIRED_CONFIRMATIONS",
                str(DEFAULT_REQUIRED_CONFIRMATIONS),
            )
        )
        expected_version = os.environ.get(
            "TRUSTLOG_CONTRACT_VERSION", DEFAULT_CONTRACT_VERSION
        ).strip()
        timeout = int(
            os.environ.get(
                "TRUSTLOG_RPC_TIMEOUT_SECONDS", str(DEFAULT_RPC_TIMEOUT_SECONDS)
            )
        )

        provider = Web3.HTTPProvider(rpc_url, request_kwargs={"timeout": timeout})
        return SepoliaChainReader(
            web3=Web3(provider),
            contract_address=contract_address,
            chain_id=chain_id,
            required_confirmations=confirmations,
            expected_version=expected_version,
        )
    except Exception as exc:
        return _DegradedChainReader(str(exc))
