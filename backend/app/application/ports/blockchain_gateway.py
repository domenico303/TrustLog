from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum


class AnchorStatus(StrEnum):
    PENDING = "pending"
    CONFIRMED = "confirmed"
    FAILED = "failed"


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