from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum

from app.domain.v2 import PreparedTx


class AnchorStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    FAILED = "failed"


class BlockchainGatewayError(Exception):
    """Base error raised by blockchain gateway adapters."""


class TransientBlockchainError(BlockchainGatewayError):
    """Retryable error caused by RPC timeout, network outage, or node unavailability."""


class PermanentBlockchainError(BlockchainGatewayError):
    """Non-retryable error such as contract revert, wrong chain ID, or invalid configuration."""


class AnchorConflictError(PermanentBlockchainError):
    """On-chain state disagrees with the expected block hash for a block ID."""


class ReadOnlyGatewayError(BlockchainGatewayError):
    """Write operation attempted on a gateway configured without a signing key."""


class BlockchainGatewayPort(ABC):
    """Outbound port for anchoring block hashes and reading on-chain references."""

    @abstractmethod
    def publish(self, block_id: int, block_hash: bytes) -> str:
        """Publish a 32-byte block hash for a sequential block_id (starting at 1).

        Returns the transaction reference as a 0x-prefixed hexadecimal string.
        Raises ValueError if block_id < 1 or block_hash is not 32 non-zero bytes.
        """

    @abstractmethod
    def status(self, tx_hash: str) -> AnchorStatus:
        """Return the current status (pending, confirmed, failed) of a transaction."""

    @abstractmethod
    def last_anchored_id(self) -> int:
        """Return the highest confirmed block ID (0 if no block is anchored yet)."""

    @abstractmethod
    def read_hash(self, block_id: int) -> bytes | None:
        """Return the confirmed 32-byte block hash for block_id, or None if absent."""


class RecoverableBlockchainGatewayPort(BlockchainGatewayPort):
    """V2 extension adding locally signed preparation and idempotent broadcast."""

    @abstractmethod
    def prepare(self, block_id: int, block_hash: bytes) -> PreparedTx:
        """Sign an anchoring transaction locally without broadcasting it.

        Returns the prepared payload (chain_id, contract, nonce, tx_hash, raw_tx)
        so the caller can persist it before broadcast for crash reconciliation.
        """

    @abstractmethod
    def broadcast(self, attempt: PreparedTx) -> str:
        """Broadcast a previously prepared raw transaction and return its 0x tx_hash."""

    def publish(self, block_id: int, block_hash: bytes) -> str:
        attempt = self.prepare(block_id, block_hash)
        return self.broadcast(attempt)
