"""Fake V3 conformi alle porte del kit, per i test audit-log e la preview locale.

NON per produzione: la composizione li accetta solo con ``TRUSTLOG_ADAPTERS=simulated``
(che il bootstrap V2 ammette solo con ``APP_ENV=development``). Lavorano sopra
``InMemoryPersistence`` e ``SimulatedAnchorGateway`` della V2, quindi la stessa
istanza vede acquisizioni, worker e audit.

Iniezione dei guasti per i test: letture locali che falliscono dopo N chiamate,
prenotazione persa al rilascio, RPC assente o caduto a metà, vista invalidata,
scrittura del rapporto fallita.
"""

from __future__ import annotations

import os
import hashlib
import threading
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from copy import deepcopy
from dataclasses import replace
from typing import Any

from app.application.ports.v3 import ChainView, CycleBusy, Mode
from app.domain.v2 import BlockBundle, CheckResult, Issue
from app.infrastructure.simulated import (
    InMemoryPersistence,
    SimulatedAnchorGateway,
    SimulatedEvidenceService,
    _aad,
    _digest,
    _header_bytes,
    _merkle,
)


class ChainUnavailable(RuntimeError):
    """RPC non raggiungibile (simulato). Il caso d'uso tratta ogni errore del lettore."""


class ViewInvalidated(ChainUnavailable):
    """Il riferimento fissato è cambiato durante le letture (simulato)."""


# ---------------------------------------------------------------------- AuditStore

class _Read:
    def __init__(self, store: InMemoryAuditStore) -> None:
        self._store = store

    def _tick(self) -> None:
        store = self._store
        store.reads += 1
        if store.fail_reads_after is not None and store.reads > store.fail_reads_after:
            raise ConnectionError("lettura PostgreSQL fallita (simulata)")

    def local_ids(self, first: int, last: int | None) -> tuple[int, ...]:
        self._tick()
        with self._store.db.lock:
            return tuple(sorted(i for i in self._store.db.state.blocks
                                if i >= first and (last is None or i <= last)))

    def load_optional(self, block_id: int) -> BlockBundle | None:
        self._tick()
        try:
            return self._store.db.blocks.load(block_id)
        except KeyError:
            return None


class InMemoryAuditStore:
    """Prenotazione del ciclo: un solo audit; acquisizione e claim esclusi durante l'audit.

    Regole del gate (§1.2.4): ``ordinary`` solo senza ancoraggi in corso o falliti;
    ``diagnostic`` solo dopo un fallimento definitivo, con il recupero fermo.
    """

    def __init__(self, db: InMemoryPersistence) -> None:
        self.db = db
        self.holder: Mode | None = None
        self.reads = 0
        self.fail_reads_after: int | None = None
        self.lose_reservation = False
        self.recovery_running = False
        self._lock = threading.Lock()
        self.cycles = 0
        # Esclusione verso acquisizione e pubblicazione (attributi d'istanza che
        # oscurano i metodi originali, senza modificare il modulo V2).
        gate_open, claim_due = db.gate_open, db.anchors.claim_due
        db.gate_open = lambda: self.holder is None and gate_open()  # type: ignore[method-assign]
        db.anchors.claim_due = (  # type: ignore[method-assign]
            lambda now: None if self.holder is not None else claim_due(now))

    def _check(self, mode: Mode) -> None:
        if self.holder is not None:
            raise CycleBusy("audit_running")
        statuses = {job.status for job in self.db.state.jobs.values()}
        if "pending" in statuses:
            raise CycleBusy("anchoring_in_progress")
        failed = bool(statuses & {"failed", "suspended"})
        if mode == "ordinary" and failed:
            raise CycleBusy("diagnostic_required")
        if mode == "diagnostic" and not failed:
            raise CycleBusy("diagnostic_not_allowed")
        if mode == "diagnostic" and self.recovery_running:
            raise CycleBusy("recovery_running")

    @contextmanager
    def audit(self, mode: Mode) -> Iterator[_Read]:
        with self._lock:
            with self.db.lock:
                self._check(mode)
            self.holder = mode
            self.cycles += 1
        try:
            yield _Read(self)
        finally:
            self.holder = None
        if self.lose_reservation:
            raise RuntimeError("prenotazione scaduta e acquisita da un altro processo")


def delete_block(db: InMemoryPersistence, block_id: int) -> None:
    """Solo test: elimina un blocco dall'archivio locale (cancellazione dal DB)."""
    with db.lock:
        bundle = db.state.blocks.pop(block_id)
        db.state.by_key.pop((bundle.header.source_id, bundle.header.submission_id), None)


# ---------------------------------------------------------------------- EvidenceDigest

class SimulatedEvidenceDigest:
    """Controlli L1/L2 senza decifrare e senza firmare, con le primitive simulate V2."""

    def __init__(self, service: SimulatedEvidenceService) -> None:
        self._service = service
        self.decrypt_calls = 0  # deve restare zero: il percorso di audit non decifra

    def check_records(self, bundle: BlockBundle) -> CheckResult:
        issues = [Issue("digest_mismatch", r.position) for r in bundle.records
                  if _digest(_aad(r), r.nonce, r.ciphertext, r.tag) != r.digest]
        return CheckResult(tuple(issues))

    def check_structure(self, bundle: BlockBundle, expected_prev_hash: bytes) -> CheckResult:
        return self._service.verify_l2(bundle, expected_prev_hash)  # solo chiave pubblica

    def rebuilt_hash(self, bundle: BlockBundle) -> bytes:
        ordered = sorted(bundle.records, key=lambda r: r.position)
        digests = [_digest(_aad(r), r.nonce, r.ciphertext, r.tag) for r in ordered]
        header = replace(bundle.header, event_count=len(ordered),
                         merkle_root=_merkle(digests) if digests else bundle.header.merkle_root)
        return hashlib.sha256(_header_bytes(header)).digest()


# ---------------------------------------------------------------------- ChainReader

class SimulatedChainReader:
    """Vista fissata del contratto simulato: copia dello stato al momento di snapshot()."""

    def __init__(self, gateway: SimulatedAnchorGateway) -> None:
        self._gateway = gateway
        self.unavailable = False
        self.fail_after: int | None = None  # hash_at riusciti prima della caduta
        self.invalidate_after: int | None = None
        self.snapshots = 0
        self.reads = 0
        self._views: dict[str, dict[int, bytes]] = {}

    def snapshot(self) -> ChainView:
        if self.unavailable:
            raise ChainUnavailable("RPC non raggiungibile (simulato)")
        self.snapshots += 1
        with self._gateway._lock:
            state = dict(self._gateway.contract_state)
        height = 1000 + self.snapshots
        ref = "0x" + hashlib.sha256(b"ref|%d" % height).hexdigest()
        self._views[ref] = state
        return ChainView(self._gateway.chain_id, self._gateway.contract, height, ref,
                         max(state, default=0))

    def hash_at(self, view: ChainView, block_id: int) -> bytes | None:
        if self.unavailable or (self.fail_after is not None and self.reads >= self.fail_after):
            raise ChainUnavailable("RPC caduto durante le letture (simulato)")
        if self.invalidate_after is not None and self.reads >= self.invalidate_after:
            raise ViewInvalidated("riorganizzazione: riferimento cambiato (simulata)")
        self.reads += 1
        return self._views[view.block_ref].get(block_id)


# ---------------------------------------------------------------------- ReportStore

class InMemoryReportStore:
    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._docs: dict[str, dict[str, Any]] = {}
        self._order: list[str] = []
        self.fail_next_save = False

    def save(self, document: Mapping[str, Any]) -> None:
        with self._lock:
            if self.fail_next_save:
                self.fail_next_save = False
                raise ConnectionError("scrittura del rapporto fallita (simulata)")
            report_id = str(document["report_id"])
            if report_id in self._docs:
                raise ValueError("report_id duplicato")
            self._docs[report_id] = deepcopy(dict(document))
            self._order.append(report_id)

    def get(self, report_id: str) -> dict[str, Any] | None:
        with self._lock:
            doc = self._docs.get(report_id)
            return deepcopy(doc) if doc else None

    def recent(self, *, block_id: int | None = None, offset: int = 0,
               limit: int = 20) -> tuple[list[dict[str, Any]], int]:
        with self._lock:
            docs = [self._docs[i] for i in reversed(self._order)]
        docs.sort(key=lambda d: (d["checked_at"], d["report_id"]), reverse=True)
        if block_id is not None:
            docs = [d for d in docs if block_id in d.get("block_ids", ())]
        return [deepcopy(d) for d in docs[offset:offset + limit]], len(docs)


# ---------------------------------------------------------------------- EventCatalog

class InMemoryEventCatalog:
    """``list_blocks`` con la stessa forma del contratto Database (p. 10)."""

    def __init__(self, db: InMemoryPersistence) -> None:
        self._db = db

    def list_blocks(self, *, source_id: str | None, first: int | None, last: int | None,
                    offset: int, limit: int) -> list[dict[str, Any]]:
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("offset ≥ 0, limit 1–100")
        with self._db.lock:
            rows = []
            for block_id in sorted(self._db.state.blocks):
                h = self._db.state.blocks[block_id].header
                if source_id is not None and h.source_id != source_id:
                    continue
                if (first is not None and block_id < first) or (last is not None and block_id > last):
                    continue
                job = self._db.state.jobs.get(block_id)
                rows.append({"block_id": block_id, "source_id": h.source_id,
                             "submission_id": h.submission_id, "event_count": h.event_count,
                             "anchor_status": job.status if job else None})
        return rows[offset:offset + limit]

    def load(self, block_id: int) -> BlockBundle:
        return self._db.blocks.load(block_id)


# ---------------------------------------------------------------------- Demo Factories

_DEMO_GATEWAY_LOCK = threading.Lock()
_DEMO_GATEWAY: SimulatedAnchorGateway | None = None


def build_demo_simulated_gateway() -> SimulatedAnchorGateway:
    """Shared in-memory AnchorGateway for the default cross-platform demo stack."""
    global _DEMO_GATEWAY
    with _DEMO_GATEWAY_LOCK:
        if _DEMO_GATEWAY is None:
            state = os.environ.get("TRUSTLOG_SIM_STATE")
            if state:
                from app.infrastructure.persistent_sim_gateway import PersistentDemoGateway
                _DEMO_GATEWAY = PersistentDemoGateway(state)
            else:
                _DEMO_GATEWAY = SimulatedAnchorGateway(confirmations_needed=1)
        return _DEMO_GATEWAY


def build_demo_simulated_chain_reader() -> SimulatedChainReader:
    """Read-only ChainReader bound to the shared demo simulated gateway."""
    return SimulatedChainReader(build_demo_simulated_gateway())

