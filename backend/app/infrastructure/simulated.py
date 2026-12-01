"""Simulated V2 adapters for tests and local development without Docker.

NOT for production: the bootstrap accepts them only with ``APP_ENV=development`` and
``TRUSTLOG_ADAPTERS=simulated``. They reproduce the semantics agreed with the other
branches:

* persistence: lock held by ``acquisition()``, commit/rollback when leaving the
  ``with``, gate closed until every anchor job is confirmed, 60 s lease, claims that do
  not increment attempts, ``retry_at`` turning the job to failed at the fifth failure,
  ``StaleClaim`` on an expired or replaced lease, records returned ordered by position;
* evidence: AES-256-GCM, SHA-256 digest, Merkle tree, Ed25519 as on pages 8 and 16 of
  the V2 guide. It is a test double: the official vectors are feature/security's;
* gateway: contract ``block_id -> hash``, simulated confirmations, idempotent
  re-broadcast of the same signed bytes.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import UTC, datetime, timedelta
import hashlib
import json
import os
import threading
import uuid

from cryptography.exceptions import InvalidSignature, InvalidTag
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from app.domain.v2 import (
    Admin, AnchorJob, AnchorStatus, BlockBundle, BlockHeader, CheckResult, EncryptedEvent,
    EventV2, GateClosed, Issue, PreparedTx, ReceiptV2, StaleClaim, StoredSubmission,
)

LEASE = timedelta(seconds=60)
MAX_ATTEMPTS = 5
ZERO_HASH = bytes(32)

type Clock = Callable[[], datetime]


def _now() -> datetime:
    return datetime.now(UTC)


# --------------------------------------------------------------------------- persistence

@dataclass
class _Job:
    block_id: int
    block_hash: bytes
    status: str = "pending"  # pending | confirmed | failed | suspended
    attempts: int = 0
    next_at: datetime | None = None
    lease_id: str | None = None
    lease_until: datetime | None = None
    prepared: PreparedTx | None = None
    tx_hash: str | None = None
    reason: str | None = None


@dataclass
class _State:
    blocks: dict[int, BlockBundle] = field(default_factory=dict)
    by_key: dict[tuple[str, str], int] = field(default_factory=dict)
    jobs: dict[int, _Job] = field(default_factory=dict)
    admins: dict[int, Admin] = field(default_factory=dict)
    sessions: dict[bytes, tuple[int, datetime, bool]] = field(default_factory=dict)


class InMemoryPersistence:
    """State shared by the three ports, like the tables of one database."""

    def __init__(self, clock: Clock = _now) -> None:
        self.clock = clock
        self.lock = threading.RLock()
        self.state = _State()
        self.writes = 0
        self.fail_on_insert = False  # error injection halfway through persistence
        self.blocks = InMemoryBlockStore(self)
        self.anchors = InMemoryAnchorStore(self)
        self.admins = InMemoryAdminStore(self)

    def gate_open(self) -> bool:
        return all(job.status == "confirmed" for job in self.state.jobs.values())

    def anchor_status(self, block_id: int) -> AnchorStatus:
        status = self.state.jobs[block_id].status
        return status if status in ("pending", "confirmed", "failed") else "failed"

    def tamper(self, block_id: int, bundle: BlockBundle) -> None:
        """Tests only: replace the persisted material of a block."""
        with self.lock:
            self.state.blocks[block_id] = bundle


class _AcquisitionTx:
    def __init__(self, db: InMemoryPersistence) -> None:
        self._db = db
        self._reserved: tuple[int, bytes] | None = None
        self.staged: BlockBundle | None = None

    def find(self, source_id: str, submission_id: str) -> StoredSubmission | None:
        state = self._db.state
        block_id = state.by_key.get((source_id, submission_id))
        if block_id is None:
            return None
        bundle = state.blocks[block_id]
        receipt = ReceiptV2(source_id, submission_id, bundle.header.event_count, block_id,
                            self._db.anchor_status(block_id))
        return StoredSubmission(bundle, receipt)

    def reserve_next(self) -> tuple[int, bytes]:
        if not self._db.gate_open():
            raise GateClosed()
        state = self._db.state
        last = max(state.blocks, default=0)
        prev = state.blocks[last].block_hash if last else ZERO_HASH
        self._reserved = (last + 1, prev)
        return self._reserved

    def insert(self, bundle: BlockBundle) -> ReceiptV2:
        if self._reserved is None or bundle.header.block_id != self._reserved[0]:
            raise RuntimeError("insert without a matching reserve_next")
        if self._db.fail_on_insert:
            raise RuntimeError("forced failure halfway through persistence")
        self.staged = bundle
        h = bundle.header
        return ReceiptV2(h.source_id, h.submission_id, h.event_count, h.block_id, "pending")


class InMemoryBlockStore:
    def __init__(self, db: InMemoryPersistence) -> None:
        self._db = db

    @contextmanager
    def acquisition(self) -> Iterator[_AcquisitionTx]:
        with self._db.lock:
            tx = _AcquisitionTx(self._db)
            yield tx  # an exception here = rollback: nothing staged is applied
            if tx.staged is not None:  # commit
                bundle = tx.staged
                h = bundle.header
                key = (h.source_id, h.submission_id)
                if key in self._db.state.by_key:
                    raise RuntimeError("unique violation on the submission key")
                self._db.state.blocks[h.block_id] = bundle
                self._db.state.by_key[key] = h.block_id
                self._db.state.jobs[h.block_id] = _Job(h.block_id, bundle.block_hash)
                self._db.writes += 1

    def load(self, block_id: int) -> BlockBundle:
        with self._db.lock:
            bundle = self._db.state.blocks[block_id]  # KeyError when missing
            records = tuple(sorted(bundle.records, key=lambda r: r.position))
            return replace(bundle, records=records)


class InMemoryAnchorStore:
    def __init__(self, db: InMemoryPersistence) -> None:
        self._db = db

    def claim_due(self, now: datetime) -> AnchorJob | None:
        with self._db.lock:
            for job in sorted(self._db.state.jobs.values(), key=lambda j: j.block_id):
                if job.status != "pending":
                    continue
                if job.next_at and job.next_at > now:
                    continue
                if job.lease_until and job.lease_until > now:
                    continue
                job.lease_id = uuid.uuid4().hex
                job.lease_until = now + LEASE
                return AnchorJob(job.block_id, job.block_hash, job.attempts, job.prepared,
                                 job.lease_id)
            return None

    def _owned(self, handle: AnchorJob) -> _Job:
        job = self._db.state.jobs.get(handle.block_id)
        if (job is None or job.lease_id != handle.lease_id or job.lease_until is None
                or job.lease_until <= self._db.clock()):
            raise StaleClaim()
        return job

    def save_prepared(self, job: AnchorJob, attempt: PreparedTx) -> None:
        with self._db.lock:
            self._owned(job).prepared = attempt

    def mark_broadcast(self, job: AnchorJob, tx_hash: str) -> None:
        with self._db.lock:
            self._owned(job).tx_hash = tx_hash

    def confirm(self, job: AnchorJob, tx_hash: str) -> None:
        with self._db.lock:
            row = self._owned(job)
            row.status, row.tx_hash, row.lease_id, row.lease_until = "confirmed", tx_hash, None, None

    def retry_at(self, job: AnchorJob, when: datetime, reason: str) -> None:
        with self._db.lock:
            row = self._owned(job)
            row.attempts += 1
            row.reason = reason
            row.next_at = when
            row.lease_id = row.lease_until = None
            if row.attempts >= MAX_ATTEMPTS:
                row.status = "failed"

    def suspend(self, job: AnchorJob, reason: str) -> None:
        with self._db.lock:
            row = self._owned(job)
            row.status, row.reason, row.lease_id, row.lease_until = "suspended", reason, None, None

    # Optional read for the console (AnchorInfoQuery).
    def anchor_info(self, block_id: int):
        from app.application.use_cases.v2_integrity import AnchorInfo
        with self._db.lock:
            job = self._db.state.jobs.get(block_id)
            if job is None:
                return None
            return AnchorInfo(job.status, job.tx_hash or (job.prepared and job.prepared.tx_hash),
                              job.attempts, job.reason)


class InMemoryAdminStore:
    def __init__(self, db: InMemoryPersistence) -> None:
        self._db = db

    def create_admin(self, login: str, password_hash: str) -> Admin:
        with self._db.lock:
            if any(a.login == login for a in self._db.state.admins.values()):
                raise ValueError("login already exists")
            admin = Admin(len(self._db.state.admins) + 1, login, password_hash, True)
            self._db.state.admins[admin.admin_id] = admin
            return admin

    def set_active(self, login: str, active: bool) -> None:
        with self._db.lock:
            admin = self.by_login(login)
            assert admin is not None
            self._db.state.admins[admin.admin_id] = replace(admin, active=active)

    def by_login(self, login: str) -> Admin | None:
        with self._db.lock:
            return next((a for a in self._db.state.admins.values() if a.login == login), None)

    def open_session(self, admin_id: int, token_digest: bytes, expires_at: datetime) -> None:
        with self._db.lock:
            self._db.state.sessions[token_digest] = (admin_id, expires_at, False)

    def resolve_session(self, token_digest: bytes, now: datetime) -> Admin | None:
        with self._db.lock:
            row = self._db.state.sessions.get(token_digest)
            if row is None:
                return None
            admin_id, expires_at, revoked = row
            admin = self._db.state.admins.get(admin_id)
            if revoked or expires_at <= now or admin is None or not admin.active:
                return None
            return admin

    def revoke_session(self, token_digest: bytes) -> None:
        with self._db.lock:
            row = self._db.state.sessions.get(token_digest)
            if row is not None:
                self._db.state.sessions[token_digest] = (row[0], row[1], True)


# --------------------------------------------------------------------------- evidence

def _cjson(value: object) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _ts(value: datetime) -> str:
    return value.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def _aad(r: EncryptedEvent | None = None, **kw) -> dict:
    if r is not None:
        kw = dict(source_id=r.source_id, submission_id=r.submission_id, position=r.position,
                  event_id=r.event_id, timestamp=r.timestamp, admin_id=r.admin_id,
                  action_type=r.action_type, metadata=r.metadata)
    return {"version": 2, **kw, "timestamp": _ts(kw["timestamp"])}


def _digest(aad: dict, nonce: bytes, ciphertext: bytes, tag: bytes) -> bytes:
    return hashlib.sha256(_cjson({"aad": aad, "nonce": nonce.hex(),
                                  "ciphertext": ciphertext.hex(), "tag": tag.hex()})).digest()


def _merkle(digests: list[bytes]) -> bytes:
    level = [hashlib.sha256(b"\x00" + d).digest() for d in digests]
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [hashlib.sha256(b"\x01" + level[i] + level[i + 1]).digest()
                 for i in range(0, len(level), 2)]
    return level[0]


def _header_bytes(h: BlockHeader) -> bytes:
    return _cjson({"version": h.version, "block_id": h.block_id, "source_id": h.source_id,
                   "submission_id": h.submission_id, "merkle_root": h.merkle_root.hex(),
                   "event_count": h.event_count, "closed_at": _ts(h.closed_at),
                   "prev_hash": h.prev_hash.hex()})


class SimulatedEvidenceService:
    def __init__(self, aes_key: bytes | None = None,
                 signing_key: Ed25519PrivateKey | None = None) -> None:
        self._aes = AESGCM(aes_key or AESGCM.generate_key(bit_length=256))
        self._sk = signing_key or Ed25519PrivateKey.generate()
        self._pk = self._sk.public_key()

    def seal(self, event: EventV2, source_id: str, submission_id: str,
             position: int) -> EncryptedEvent:
        ts = datetime.fromisoformat(_ts(event.timestamp).replace("Z", "+00:00"))
        aad = _aad(source_id=source_id, submission_id=submission_id, position=position,
                   event_id=event.event_id, timestamp=ts, admin_id=event.admin_id,
                   action_type=event.action_type, metadata=event.metadata)
        nonce = os.urandom(12)
        sealed = self._aes.encrypt(nonce, _cjson(event.payload), _cjson(aad))
        ciphertext, tag = sealed[:-16], sealed[-16:]
        return EncryptedEvent(source_id, submission_id, position, event.event_id, ts,
                              event.admin_id, event.action_type, event.metadata, nonce,
                              ciphertext, tag, _digest(aad, nonce, ciphertext, tag))

    def open_event(self, record: EncryptedEvent) -> EventV2:
        plain = self._aes.decrypt(record.nonce, record.ciphertext + record.tag,
                                  _cjson(_aad(record)))
        return EventV2(record.event_id, record.timestamp, record.admin_id, record.action_type,
                       json.loads(plain), record.metadata)

    def close_block(self, block_id: int, prev_hash: bytes, records: tuple[EncryptedEvent, ...],
                    closed_at: datetime) -> BlockBundle:
        ordered = tuple(sorted(records, key=lambda r: r.position))
        closed = datetime.fromisoformat(_ts(closed_at).replace("Z", "+00:00"))
        header = BlockHeader(2, block_id, ordered[0].source_id, ordered[0].submission_id,
                             _merkle([r.digest for r in ordered]), len(ordered), closed, prev_hash)
        block_hash = hashlib.sha256(_header_bytes(header)).digest()
        return BlockBundle(ordered, header, block_hash, self._sk.sign(block_hash))

    def verify_l1(self, records: tuple[EncryptedEvent, ...]) -> CheckResult:
        issues = []
        for r in records:
            aad = _aad(r)
            if _digest(aad, r.nonce, r.ciphertext, r.tag) != r.digest:
                issues.append(Issue("digest_mismatch", r.position))
                continue
            try:
                self._aes.decrypt(r.nonce, r.ciphertext + r.tag, _cjson(aad))
            except InvalidTag:
                issues.append(Issue("gcm_auth_failed", r.position))
        return CheckResult(tuple(issues))

    def verify_l2(self, bundle: BlockBundle, expected_prev_hash: bytes) -> CheckResult:
        h, records, issues = bundle.header, bundle.records, []
        if [r.position for r in records] != list(range(len(records))):
            issues.append(Issue("order"))
        if h.event_count != len(records):
            issues.append(Issue("event_count"))
        if any((r.source_id, r.submission_id) != (h.source_id, h.submission_id) for r in records):
            issues.append(Issue("submission_mismatch"))
        if records and _merkle([r.digest for r in records]) != h.merkle_root:
            issues.append(Issue("merkle_root_mismatch"))
        if h.prev_hash != expected_prev_hash:
            issues.append(Issue("prev_hash_mismatch"))
        if hashlib.sha256(_header_bytes(h)).digest() != bundle.block_hash:
            issues.append(Issue("block_hash_mismatch"))
        if not bundle.signature:
            issues.append(Issue("signature_missing"))
        else:
            try:
                self._pk.verify(bundle.signature, bundle.block_hash)
            except InvalidSignature:
                issues.append(Issue("signature_invalid"))
        return CheckResult(tuple(issues))


# --------------------------------------------------------------------------- gateway

class SimulatedAnchorGateway:
    """Simulated network: a block_id -> hash contract and a set of transactions."""

    def __init__(self, confirmations_needed: int = 0, chain_id: int = 31337,
                 contract: str = "0x" + "a1" * 20) -> None:
        self.chain_id = chain_id
        self.contract = contract
        self.confirmations_needed = confirmations_needed
        self.contract_state: dict[int, bytes] = {}
        self.txs: dict[str, dict] = {}  # tx_hash -> {block_id, hash, seen, status}
        self.prepared = 0
        self.broadcasts = 0
        self.fail_broadcasts = 0  # broadcasts failing before one succeeds
        self.revert_next = False
        self.lose_tx = False  # the network "forgets" the tx (e.g. restarted node)
        self._nonce = 0
        self._lock = threading.Lock()

    def prepare(self, block_id: int, block_hash: bytes) -> PreparedTx:
        with self._lock:
            nonce, self._nonce = self._nonce, self._nonce + 1
            self.prepared += 1
            raw = b"simtx|%d|%s|%d|%d" % (self.chain_id, self.contract.encode(), nonce, block_id) \
                + b"|" + block_hash.hex().encode()
            return PreparedTx(self.chain_id, self.contract, nonce,
                              "0x" + hashlib.sha256(raw).hexdigest(), raw)

    def broadcast(self, attempt: PreparedTx) -> str:
        with self._lock:
            self.broadcasts += 1
            if self.fail_broadcasts > 0:
                self.fail_broadcasts -= 1
                raise ConnectionError("RPC not reachable (simulated)")
            if attempt.tx_hash not in self.txs:  # same bytes re-sent: idempotent
                parts = attempt.raw_tx.split(b"|")
                status = "failed" if self.revert_next else "pending"
                self.revert_next = False
                self.txs[attempt.tx_hash] = {"block_id": int(parts[4]),
                                             "hash": bytes.fromhex(parts[5].decode()),
                                             "seen": 0, "status": status}
            return attempt.tx_hash

    def status(self, tx_hash: str) -> AnchorStatus:
        with self._lock:
            tx = self.txs.get(tx_hash)
            if tx is None or self.lose_tx:
                return "pending"
            if tx["status"] == "pending":
                tx["seen"] += 1
                if tx["seen"] > self.confirmations_needed:
                    if tx["block_id"] in self.contract_state:
                        tx["status"] = "failed"  # the contract rejects IDs already written
                    else:
                        self.contract_state[tx["block_id"]] = tx["hash"]
                        tx["status"] = "confirmed"
            return tx["status"]

    def last_anchored_id(self) -> int:
        with self._lock:
            return max(self.contract_state, default=0)

    def read_hash(self, block_id: int) -> bytes | None:
        with self._lock:
            return self.contract_state.get(block_id)
