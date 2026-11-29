"""Tipi condivisi TrustLog V2. Baseline 1, Python 3.12."""
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

type Json = None | bool | int | float | str | list[Json] | dict[str, Json]
type AnchorStatus = Literal["pending", "confirmed", "failed"]


@dataclass(frozen=True)
class EventV2:
    event_id: str
    timestamp: datetime
    admin_id: str
    action_type: str
    payload: dict[str, Json]
    metadata: dict[str, Json]


@dataclass(frozen=True)
class SubmissionV2:
    source_id: str
    submission_id: str
    events: tuple[EventV2, ...]


@dataclass(frozen=True)
class EncryptedEvent:
    source_id: str
    submission_id: str
    position: int
    event_id: str
    timestamp: datetime
    admin_id: str
    action_type: str
    metadata: dict[str, Json]
    nonce: bytes
    ciphertext: bytes
    tag: bytes
    digest: bytes


@dataclass(frozen=True)
class BlockHeader:
    version: int
    block_id: int
    source_id: str
    submission_id: str
    merkle_root: bytes
    event_count: int
    closed_at: datetime
    prev_hash: bytes


@dataclass(frozen=True)
class BlockBundle:
    records: tuple[EncryptedEvent, ...]
    header: BlockHeader
    block_hash: bytes
    signature: bytes


@dataclass(frozen=True)
class ReceiptV2:
    source_id: str
    submission_id: str
    event_count: int
    block_id: int
    anchor_status: AnchorStatus


@dataclass(frozen=True)
class StoredSubmission:
    bundle: BlockBundle
    receipt: ReceiptV2


@dataclass(frozen=True)
class Issue:
    code: str
    position: int | None = None


@dataclass(frozen=True)
class CheckResult:
    issues: tuple[Issue, ...] = ()

    @property
    def ok(self) -> bool:
        return not self.issues


@dataclass(frozen=True)
class Admin:
    admin_id: int
    login: str
    password_hash: str
    active: bool


@dataclass(frozen=True)
class PreparedTx:
    chain_id: int
    contract: str
    nonce: int
    tx_hash: str
    raw_tx: bytes


@dataclass(frozen=True)
class AnchorJob:
    block_id: int
    block_hash: bytes
    attempts: int
    prepared: PreparedTx | None
    lease_id: str


class GateClosed(Exception):
    """Nuovo invio sospeso."""


class StaleClaim(Exception):
    """Lease scaduto o già sostituito."""
