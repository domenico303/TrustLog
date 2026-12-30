"""Read-only block verification with a public signature verification function."""
from collections.abc import Callable
from dataclasses import replace
from hashlib import sha256

from app.domain.evidence import digest, header_bytes, root
from app.domain.v2 import BlockBundle, CheckResult, Issue


class AuditEvidence:
    def __init__(self, verify: Callable[[bytes, bytes], bool]):
        self._verify = verify

    def check_records(self, bundle: BlockBundle) -> CheckResult:
        issues = []
        for record in bundle.records:
            try:
                computed = digest(record)
                if len(record.nonce) != 12 or len(record.tag) != 16:
                    issues.append(Issue("invalid_record", record.position))
                if computed != record.digest:
                    issues.append(Issue("digest_mismatch", record.position))
            except (TypeError, ValueError, OverflowError, AttributeError):
                issues.append(Issue("invalid_record", record.position))
        return CheckResult(tuple(issues))

    def _rebuilt_header(self, bundle):
        records = [replace(record, digest=digest(record)) for record in bundle.records]
        return replace(bundle.header, merkle_root=root(records), event_count=len(records))

    def rebuilt_hash(self, bundle: BlockBundle) -> bytes:
        return sha256(header_bytes(self._rebuilt_header(bundle))).digest()

    def check_structure(self, bundle: BlockBundle, expected_prev_hash: bytes) -> CheckResult:
        header = bundle.header
        issues = []
        if header.version != 2 or header.block_id < 1:
            issues.append(Issue("invalid_header"))
        if (len(header.prev_hash) != 32 or header.prev_hash != expected_prev_hash
                or (header.block_id == 1 and header.prev_hash != bytes(32))):
            issues.append(Issue("previous_hash"))
        if not bundle.records or len(bundle.records) != header.event_count:
            issues.append(Issue("event_count"))
        for index, record in enumerate(bundle.records):
            if record.position != index:
                issues.append(Issue("record_order", index))
            if (record.source_id, record.submission_id) != (header.source_id, header.submission_id):
                issues.append(Issue("record_context", index))
        computed_hash = None
        try:
            rebuilt = self._rebuilt_header(bundle)
            if rebuilt.merkle_root != header.merkle_root:
                issues.append(Issue("merkle_root"))
            computed_hash = sha256(header_bytes(rebuilt)).digest()
            if computed_hash != bundle.block_hash:
                issues.append(Issue("header_hash"))
        except (ValueError, TypeError, OverflowError, AttributeError):
            issues.append(Issue("unrebuildable_header"))
        if not bundle.signature:
            issues.append(Issue("missing_signature"))
        elif computed_hash is not None and not self._verify(computed_hash, bundle.signature):
            issues.append(Issue("invalid_signature"))
        return CheckResult(tuple(issues))
