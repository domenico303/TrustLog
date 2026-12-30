"""Canonical evidence, Merkle tree, block construction and integrity rules."""
import json
from dataclasses import replace
from datetime import UTC, datetime
from hashlib import sha256

from app.domain.keys import DecryptionError, EncryptedRecord, KeyManagementPort
from app.domain.v2 import BlockBundle, BlockHeader, CheckResult, EncryptedEvent, EventV2, Issue


def canonical(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"),
                      allow_nan=False).encode("utf-8")


def instant(value):
    if value.utcoffset() is None:
        raise ValueError("timezone required")
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


def aad(record):
    return dict(version=2, source_id=record.source_id, submission_id=record.submission_id,
                position=record.position, event_id=record.event_id, timestamp=instant(record.timestamp),
                admin_id=record.admin_id, action_type=record.action_type, metadata=record.metadata)


def digest(record):
    return sha256(canonical(dict(aad=aad(record), nonce=record.nonce.hex(),
                                 ciphertext=record.ciphertext.hex(), tag=record.tag.hex()))).digest()


def root(records):
    level = [sha256(b"\x00" + r.digest).digest() for r in records]
    if not level:
        raise ValueError("empty block")
    while len(level) > 1:
        if len(level) % 2:
            level.append(level[-1])
        level = [sha256(b"\x01" + level[i] + level[i + 1]).digest() for i in range(0, len(level), 2)]
    return level[0]


def header_bytes(h):
    return canonical(dict(version=h.version, block_id=h.block_id, source_id=h.source_id,
                          submission_id=h.submission_id, merkle_root=h.merkle_root.hex(),
                          event_count=h.event_count, closed_at=instant(h.closed_at),
                          prev_hash=h.prev_hash.hex()))


class BlockEvidence:
    def __init__(self, keys: KeyManagementPort):
        self._keys = keys

    def seal(self, event: EventV2, source_id: str, submission_id: str, position: int) -> EncryptedEvent:
        instant(event.timestamp)
        if position < 0:
            raise ValueError("negative position")
        record = EncryptedEvent(source_id, submission_id, position, event.event_id,
                                event.timestamp.astimezone(UTC), event.admin_id, event.action_type,
                                json.loads(canonical(event.metadata)), b"", b"", b"", b"")
        enc = self._keys.encrypt(canonical(event.payload), associated_data=canonical(aad(record)))
        record = replace(record, nonce=enc.nonce, ciphertext=enc.ciphertext, tag=enc.tag)
        return replace(record, digest=digest(record))

    def open_event(self, record: EncryptedEvent) -> EventV2:
        enc = EncryptedRecord(record.nonce, record.ciphertext, record.tag)
        raw = self._keys.decrypt(enc, associated_data=canonical(aad(record)))
        if digest(record) != record.digest:
            raise DecryptionError("record digest mismatch")
        return EventV2(record.event_id, record.timestamp, record.admin_id, record.action_type,
                       json.loads(raw), json.loads(canonical(record.metadata)))

    def verify_l1(self, records: tuple[EncryptedEvent, ...]) -> CheckResult:
        issues = []
        for r in records:
            try:
                if digest(r) != r.digest:
                    issues.append(Issue("digest_mismatch", r.position))
                self._keys.decrypt(EncryptedRecord(r.nonce, r.ciphertext, r.tag), associated_data=canonical(aad(r)))
            except DecryptionError:
                issues.append(Issue("gcm_authentication", r.position))
            except (ValueError, TypeError, OverflowError):
                issues.append(Issue("invalid_record", r.position))
        return CheckResult(tuple(issues))

    def close_block(self, block_id: int, prev_hash: bytes, records: tuple[EncryptedEvent, ...],
                    closed_at: datetime) -> BlockBundle:
        ordered = tuple(sorted(records, key=lambda record: record.position))
        if not ordered or not self.verify_l1(ordered).ok:
            raise ValueError("empty block or invalid evidence")
        first = ordered[0]
        if block_id < 1 or len(prev_hash) != 32 or (block_id == 1 and prev_hash != bytes(32)):
            raise ValueError("invalid block id or predecessor")
        for i, r in enumerate(ordered):
            if (r.position, r.source_id, r.submission_id) != (i, first.source_id, first.submission_id):
                raise ValueError("record context or position mismatch")
        instant(closed_at)
        header = BlockHeader(2, block_id, first.source_id, first.submission_id, root(ordered),
                             len(ordered), closed_at.astimezone(UTC), prev_hash)
        block_hash = sha256(header_bytes(header)).digest()
        return BlockBundle(ordered, header, block_hash, self._keys.sign(block_hash))

    def verify_l2(self, bundle: BlockBundle, expected_prev_hash: bytes) -> CheckResult:
        h, records = bundle.header, bundle.records
        issues = []
        if h.version != 2 or h.block_id < 1:
            issues.append(Issue("invalid_header"))
        if len(h.prev_hash) != 32 or h.prev_hash != expected_prev_hash or (h.block_id == 1 and h.prev_hash != bytes(32)):
            issues.append(Issue("previous_hash"))
        if not records or h.event_count != len(records):
            issues.append(Issue("event_count"))
        for index, r in enumerate(records):
            if r.position != index:
                issues.append(Issue("record_order", index))
            if (r.source_id, r.submission_id) != (h.source_id, h.submission_id):
                issues.append(Issue("record_context", index))
        if records and root(records) != h.merkle_root:
            issues.append(Issue("merkle_root"))
        try:
            if sha256(header_bytes(h)).digest() != bundle.block_hash:
                issues.append(Issue("header_hash"))
        except (ValueError, TypeError):
            issues.append(Issue("invalid_header"))
        if not bundle.signature:
            issues.append(Issue("missing_signature"))
        elif not self._keys.verify(bundle.block_hash, bundle.signature):
            issues.append(Issue("invalid_signature"))
        return CheckResult(tuple(issues))
