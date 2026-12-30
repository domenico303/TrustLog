"""Contratti aggiuntivi V3. Le porte V2 rimangono valide."""
from contextlib import AbstractContextManager
from dataclasses import dataclass
from typing import Literal, Protocol

from app.domain.v2 import BlockBundle, CheckResult

Verdict = Literal["passed", "anomalous", "inconclusive"]
Mode = Literal["ordinary", "diagnostic"]


@dataclass(frozen=True)
class ChainView:
    chain_id: int
    contract: str
    height: int
    block_ref: str  # Hash del blocco Ethereum di riferimento
    last_id: int


@dataclass(frozen=True)
class Finding:
    level: Literal[1, 2, 3]
    verdict: Verdict
    code: str
    block_id: int
    position: int | None = None


class CycleBusy(Exception):
    """Ciclo incompatibile in corso."""


class AuditRead(Protocol):
    def local_ids(self, first: int, last: int | None) -> tuple[int, ...]: ...
    def load_optional(self, block_id: int) -> BlockBundle | None: ...


class AuditStore(Protocol):
    def audit(self, mode: Mode) -> AbstractContextManager[AuditRead]: ...


class EvidenceDigest(Protocol):
    def check_records(self, bundle: BlockBundle) -> CheckResult: ...
    def check_structure(self, bundle: BlockBundle, expected_prev_hash: bytes) -> CheckResult: ...
    def rebuilt_hash(self, bundle: BlockBundle) -> bytes: ...


class ChainReader(Protocol):
    def snapshot(self) -> ChainView: ...
    def hash_at(self, view: ChainView, block_id: int) -> bytes | None: ...


class ReportStore(Protocol):
    """Documenti JSON di audit. ID assegnati dal caso d'uso prima del save."""
    def save(self, report: dict) -> None: ...
    def get(self, report_id: str) -> dict | None: ...
    def recent(self, *, block_id: int | None, offset: int, limit: int) -> tuple[list[dict], int]: ...


class DashboardReader(Protocol):
    def __call__(self) -> dict: ...


class RecoveryQueue(Protocol):
    def __call__(self, block_id: int, /) -> bool: ...


class ExchangeRateProvider(Protocol):
    def __call__(self) -> dict: ...
