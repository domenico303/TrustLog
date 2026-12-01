"""Administrative verification (VerifyIntegrityPort) and console (ManageSystemPort), V2.

Verification reloads the persisted material through ``BlockStore.load`` and returns,
for each level, outcome, verified object and reason. It never touches the gate: a
diagnostic verification after an error leaves the suspension unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Literal, Protocol

from app.application.ports.v2 import AnchorGateway, BlockStore, EvidenceService
from app.application.use_cases.v2_anchor_worker import AnchorWorker, expected_prev_hash
from app.application.use_cases.v2_audit_trail import AuditTrail
from app.domain.v2 import BlockBundle, CheckResult, Issue


class BlockNotFound(Exception):
    pass


@dataclass(frozen=True)
class LevelReport:
    level: Literal["L1", "L2"]
    target: str
    ok: bool
    issues: tuple[Issue, ...]

    @property
    def reason(self) -> str:
        if self.ok:
            return "ok"
        return ", ".join(
            i.code if i.position is None else f"{i.code}@{i.position}" for i in self.issues
        )


@dataclass(frozen=True)
class BlockVerification:
    block_id: int
    source_id: str
    submission_id: str
    event_count: int
    block_hash: bytes
    l1: LevelReport
    l2: LevelReport

    @property
    def ok(self) -> bool:
        return self.l1.ok and self.l2.ok


@dataclass(frozen=True)
class AnchorInfo:
    status: str
    tx_hash: str | None
    attempts: int | None = None
    reason: str | None = None


class AnchorInfoQuery(Protocol):
    """Optional read of the persisted anchor state (not in baseline 1 of the contract)."""

    def anchor_info(self, block_id: int) -> AnchorInfo | None: ...


type OnchainState = Literal["match", "absent", "mismatch", "unavailable", "not_checked"]


@dataclass(frozen=True)
class BlockOverview:
    verification: BlockVerification
    anchor: AnchorInfo | None
    onchain: OnchainState


def _level(level: Literal["L1", "L2"], target: str, result: CheckResult) -> LevelReport:
    return LevelReport(level, target, result.ok, tuple(result.issues))


class VerifyIntegrity:
    def __init__(self, blocks: BlockStore, evidence: EvidenceService, audit: AuditTrail) -> None:
        self._blocks = blocks
        self._evidence = evidence
        self._audit = audit

    def load(self, block_id: int) -> BlockBundle:
        try:
            return self._blocks.load(block_id)
        except LookupError as exc:  # KeyError included
            raise BlockNotFound(block_id) from exc

    def verify_block(self, block_id: int, actor: str) -> BlockVerification:
        bundle = self.load(block_id)
        prev = expected_prev_hash(self._blocks, block_id)
        header = bundle.header
        report = BlockVerification(
            block_id=block_id,
            source_id=header.source_id,
            submission_id=header.submission_id,
            event_count=header.event_count,
            block_hash=bundle.block_hash,
            l1=_level("L1", f"block:{block_id}/records", self._evidence.verify_l1(bundle.records)),
            l2=_level("L2", f"block:{block_id}", self._evidence.verify_l2(bundle, prev)),
        )
        self._audit.record(
            actor,
            "verify",
            f"block:{block_id}",
            "ok" if report.ok else "anomaly",
            f"L1={report.l1.reason}; L2={report.l2.reason}",
        )
        return report

    def block_ids(self, limit: int = 100) -> list[int]:
        """Existing IDs starting from 1 (BlockStore only exposes ``load``)."""
        ids: list[int] = []
        block_id = 1
        while len(ids) < limit:
            try:
                self._blocks.load(block_id)
            except LookupError:
                break
            ids.append(block_id)
            block_id += 1
        return ids


class AdminConsole:
    def __init__(
        self,
        verify: VerifyIntegrity,
        worker: AnchorWorker | None,
        gateway: AnchorGateway | None,
        audit: AuditTrail,
        anchor_info: AnchorInfoQuery | None = None,
    ) -> None:
        self._verify = verify
        self._worker = worker
        self._gateway = gateway
        self._audit = audit
        self._anchor_info = anchor_info

    @property
    def verify(self) -> VerifyIntegrity:
        return self._verify

    def overview(self, actor: str, limit: int = 50) -> list[BlockOverview]:
        rows = []
        for block_id in self._verify.block_ids(limit):
            verification = self._verify.verify_block(block_id, actor)
            rows.append(
                BlockOverview(
                    verification,
                    self._anchor(block_id),
                    self._onchain(block_id, verification.block_hash),
                )
            )
        return rows

    def _anchor(self, block_id: int) -> AnchorInfo | None:
        if self._anchor_info is not None:
            return self._anchor_info.anchor_info(block_id)
        if self._worker is not None and (seen := self._worker.journal.get(block_id)):
            return AnchorInfo(seen.status, seen.tx_hash, seen.attempts, seen.reason)
        return None

    def _onchain(self, block_id: int, block_hash: bytes) -> OnchainState:
        if self._gateway is None:
            return "not_checked"
        try:
            value = self._gateway.read_hash(block_id)
        except Exception:
            return "unavailable"
        if value is None:
            return "absent"
        return "match" if value == block_hash else "mismatch"

    def recover(self, actor: str) -> str:
        """Authorised recovery: one immediate reconciliation cycle on the due job.

        It does not reopen the gate by itself: only ``confirm()`` after a verified
        confirmation does.
        """
        if self._worker is None:
            self._audit.record(actor, "recover", "anchor-worker", "unavailable")
            return "unavailable"
        try:
            result = self._worker.run_once(wait_for_confirmation=False)
        except Exception as exc:
            self._audit.record(actor, "recover", "anchor-worker", "error", type(exc).__name__)
            raise
        self._audit.record(actor, "recover", "anchor-worker", result)
        return result
