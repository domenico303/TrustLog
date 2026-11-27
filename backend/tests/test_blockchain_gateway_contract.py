from __future__ import annotations

import pytest

from app.application.ports.blockchain_gateway import (
    AnchorStatus,
    BlockchainGatewayPort,
)


class InMemoryBlockchainGateway(BlockchainGatewayPort):
    """In-memory implementation of BlockchainGatewayPort for V1 contract tests."""

    def __init__(self) -> None:
        self._pending: dict[str, tuple[int, bytes]] = {}
        self._statuses: dict[str, AnchorStatus] = {}
        self._confirmed: dict[int, bytes] = {}
        self._last_anchored_id: int = 0
        self._tx_counter: int = 0

    def publish(self, block_id: int, block_hash: bytes) -> str:
        if not isinstance(block_hash, bytes) or len(block_hash) != 32:
            raise ValueError("block_hash must be exactly 32 bytes")
        if block_hash == bytes(32):
            raise ValueError("block_hash must not be all-zero")
        if not isinstance(block_id, int) or isinstance(block_id, bool) or block_id < 1:
            raise ValueError("block_id must be an integer >= 1")
        if block_id != self._last_anchored_id + 1:
            raise ValueError(
                f"Expected sequential block_id {self._last_anchored_id + 1}, got {block_id}"
            )

        self._tx_counter += 1
        tx_hash = f"0x{self._tx_counter:064x}"
        self._pending[tx_hash] = (block_id, block_hash)
        self._statuses[tx_hash] = AnchorStatus.PENDING
        return tx_hash

    def status(self, tx_hash: str) -> AnchorStatus:
        if tx_hash not in self._statuses:
            raise KeyError(f"Unknown transaction hash: {tx_hash}")
        return self._statuses[tx_hash]

    def last_anchored_id(self) -> int:
        return self._last_anchored_id

    def read_hash(self, block_id: int) -> bytes | None:
        return self._confirmed.get(block_id)

    # --- Test helper methods ---

    def confirm(self, tx_hash: str) -> None:
        if tx_hash not in self._pending:
            raise ValueError(f"Transaction is not pending: {tx_hash}")
        block_id, block_hash = self._pending.pop(tx_hash)
        if block_id != self._last_anchored_id + 1:
            self._statuses[tx_hash] = AnchorStatus.FAILED
            raise ValueError(
                f"Cannot confirm out-of-order or already anchored block {block_id}"
            )
        self._confirmed[block_id] = block_hash
        self._last_anchored_id = block_id
        self._statuses[tx_hash] = AnchorStatus.CONFIRMED

    def fail(self, tx_hash: str) -> None:
        if tx_hash not in self._pending:
            raise ValueError(f"Transaction is not pending: {tx_hash}")
        self._pending.pop(tx_hash)
        self._statuses[tx_hash] = AnchorStatus.FAILED


def test_publish_confirm_and_read_block_hash() -> None:
    gateway = InMemoryBlockchainGateway()
    block_hash = b"\x11" * 32

    assert gateway.last_anchored_id() == 0
    assert gateway.read_hash(1) is None

    tx_hash = gateway.publish(1, block_hash)

    assert tx_hash.startswith("0x")
    assert gateway.status(tx_hash) == AnchorStatus.PENDING
    assert gateway.status(tx_hash) == "pending"
    assert gateway.last_anchored_id() == 0
    assert gateway.read_hash(1) is None

    gateway.confirm(tx_hash)

    assert gateway.status(tx_hash) == AnchorStatus.CONFIRMED
    assert gateway.status(tx_hash) == "confirmed"
    assert gateway.last_anchored_id() == 1
    assert gateway.read_hash(1) == block_hash


def test_publish_rejects_31_byte_hash() -> None:
    gateway = InMemoryBlockchainGateway()

    with pytest.raises(ValueError):
        gateway.publish(1, b"\x11" * 31)


def test_publish_rejects_invalid_lengths_and_zero_hash() -> None:
    gateway = InMemoryBlockchainGateway()

    with pytest.raises(ValueError):
        gateway.publish(1, b"\x11" * 33)

    with pytest.raises(ValueError):
        gateway.publish(1, bytes(32))


def test_publish_rejects_non_sequential_or_invalid_block_id() -> None:
    gateway = InMemoryBlockchainGateway()
    valid_hash = b"\x22" * 32

    with pytest.raises(ValueError):
        gateway.publish(0, valid_hash)

    with pytest.raises(ValueError):
        gateway.publish(2, valid_hash)

    tx1 = gateway.publish(1, valid_hash)
    gateway.confirm(tx1)

    # Cannot overwrite an already anchored block
    with pytest.raises(ValueError):
        gateway.publish(1, valid_hash)


def test_failed_transaction_does_not_advance_counter() -> None:
    gateway = InMemoryBlockchainGateway()
    tx_hash = gateway.publish(1, b"\x33" * 32)

    gateway.fail(tx_hash)

    assert gateway.status(tx_hash) == AnchorStatus.FAILED
    assert gateway.last_anchored_id() == 0
    assert gateway.read_hash(1) is None