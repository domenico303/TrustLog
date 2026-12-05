"""Audit V3 per intervallo (feature/audit-log-v3, guida V3 pp. 5, 7, 11).

Due casi d'uso, entrambi con controllo dell'identità al proprio interno, anche se
chiamati fuori dalla rotta HTTP (§3.5.1):

* ``ListEvents``: consultazione paginata dei log, ordine blocco/posizione, posizione da
  zero. Mostra i campi dichiarati dalla sorgente (``declared_admin_id``) distinti
  dall'account TrustLog che consulta. Nessun payload decifrato.
* ``RunAudit``: L1 sui record scelti, L2 su tutti i blocchi che li contengono, L3
  (solo ``scope="full"``) come controllo di copertura indipendente guidato dal
  contratto. Il rapporto viene salvato con ``ReportStore`` prima di essere restituito.

Regole condivise applicate (p. 5):

* intervallo inclusivo da 1; ``last`` omesso = intera copertura locale e confermata;
* ID attesi = richiesta ∩ ``1..last_id`` della vista on-chain ∪ ID locali nel range;
* il predecessore si carica anche fuori intervallo; per genesis 32 byte zero;
* se manca un prerequisito si registra il motivo (esito inconclusivo); una firma
  invalida o una discordanza dimostrata restano anomalie;
* un errore RPC o una vista invalidata rendono inconclusive solo le letture
  coinvolte; L1/L2 restano nel rapporto;
* un intervallo vuoto è copertura zero, mai "verifica completa".
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Literal, Protocol

from app.application.ports.v3 import (
    AuditRead,
    AuditStore,
    ChainReader,
    ChainView,
    CycleBusy,
    EvidenceDigest,
    Finding,
    Mode,
    ReportStore,
    Verdict,
)
from app.application.use_cases.v2_audit_trail import AuditTrail
from app.domain.v2 import Admin, BlockBundle, CheckResult

ZERO_HASH = bytes(32)  # predecessore del blocco genesis
SCOPES = ("local", "full")
MODES = ("ordinary", "diagnostic")
LEVELS = {"L1": 1, "L2": 2, "L3": 3}  # Finding.level del kit è numerico
type AuditScope = Literal["local", "full"]
type Level = Literal["L1", "L2", "L3"]
type LevelVerdict = Verdict | Literal["not_requested"]

REPORT_VERSION = 3
MAX_SELECTION = 1000
MAX_BLOCK_ID = 2**63 - 1  # BIGINT PostgreSQL
EVENTS_MAX_LIMIT = 100
LIST_PAGE = 100  # limite massimo di list_blocks (contratto Database, p. 10)
ID_PAGE = 1000  # finestra di local_ids durante l'audit

LIMITS = (
    "Un blocco mai ancorato ed eliminato integralmente può sfuggire alla verifica.",
    "Dalla blockchain si recupera l'impronta del blocco, non il payload.",
    "La provenienza dell'operatore (admin_id) è quella dichiarata dalla sorgente.",
)


# ------------------------------------------------------------------------ errori

class AuditUnauthorized(Exception):
    """Nessuna sessione amministrativa valida (HTTP 401)."""


class AuditForbidden(Exception):
    """Identità presente ma non autorizzata all'operazione (HTTP 403)."""


class AuditRequestInvalid(ValueError):
    """Intervallo, selezione o filtri non validi (HTTP 422)."""

    def __init__(self, code: str, detail: str = "") -> None:
        super().__init__(detail or code)
        self.code = code
        self.detail = detail or code


class ReportNotSaved(Exception):
    """Il rapporto è stato prodotto ma ``ReportStore.save`` è fallito."""

    def __init__(self, document: dict[str, Any]) -> None:
        super().__init__("report_not_saved")
        self.document = document


def busy_reason(exc: CycleBusy) -> str:
    """Motivo stabile del 409: attributo ``reason`` se presente, altrimenti il messaggio."""
    return str(getattr(exc, "reason", "") or (exc.args[0] if exc.args else "") or "cycle_busy")


def authorize(actor: Admin | None) -> Admin:
    if actor is None:
        raise AuditUnauthorized()
    if not actor.active:
        raise AuditForbidden()
    return actor


def _iso(value: datetime) -> str:
    return value.astimezone(UTC).isoformat(timespec="microseconds").replace("+00:00", "Z")


# ------------------------------------------------------------------------ richiesta

@dataclass(frozen=True, order=True)
class EventRef:
    block_id: int
    position: int


@dataclass(frozen=True)
class AuditRequest:
    selection: tuple[EventRef, ...]
    first: int = 1
    last: int | None = None
    scope: AuditScope = "local"
    mode: Mode = "ordinary"

    def normalized(self) -> AuditRequest:
        if self.scope not in SCOPES:
            raise AuditRequestInvalid("invalid_scope", "scope: local oppure full")
        if self.mode not in MODES:
            raise AuditRequestInvalid("invalid_mode", "mode: ordinary oppure diagnostic")
        if not self.selection:
            raise AuditRequestInvalid("empty_selection", "seleziona almeno un log")
        selection = tuple(sorted(set(self.selection)))
        if len(selection) > MAX_SELECTION:
            raise AuditRequestInvalid("selection_too_large", f"al massimo {MAX_SELECTION} log")
        if not 1 <= self.first <= MAX_BLOCK_ID:
            raise AuditRequestInvalid("invalid_range", "first deve essere almeno 1")
        if self.last is not None and not self.first <= self.last <= MAX_BLOCK_ID:
            raise AuditRequestInvalid("invalid_range", "last deve essere almeno first")
        for ref in selection:
            if ref.block_id < 1 or ref.position < 0:
                raise AuditRequestInvalid("invalid_selection", "block_id ≥ 1, position ≥ 0")
            if ref.block_id < self.first or (self.last is not None and ref.block_id > self.last):
                raise AuditRequestInvalid(
                    "selection_outside_range",
                    f"il blocco {ref.block_id} è fuori dall'intervallo richiesto",
                )
        return AuditRequest(selection, self.first, self.last, self.scope, self.mode)


# ------------------------------------------------------------------------ esecuzione

@dataclass
class _Run:
    """Stato di una singola esecuzione (sempre dentro l'esclusione del ciclo)."""

    request: AuditRequest
    evidence: EvidenceDigest
    reader: ChainReader | None
    findings: list[Finding] = field(default_factory=list)
    missing: list[dict[str, Any]] = field(default_factory=list)
    checked: dict[str, set[int]] = field(default_factory=lambda: {"L1": set(), "L2": set(), "L3": set()})
    cache: dict[int, BlockBundle | None] = field(default_factory=dict)
    view: ChainView | None = None
    chain_error: str | None = None
    chain_hashes: dict[int, bytes | None] = field(default_factory=dict)
    expected: list[int] = field(default_factory=list)
    missing_local: list[int] = field(default_factory=list)
    unverifiable: set[int] = field(default_factory=set)
    sources: set[str] = field(default_factory=set)
    last: int = 0
    interrupted: str | None = None
    notes: set[str] = field(default_factory=set)

    # -- utilità ---------------------------------------------------------------------

    def anomaly(self, level: Level, code: str, block_id: int, position: int | None = None) -> None:
        self.findings.append(Finding(LEVELS[level], "anomalous", code, block_id, position))

    def inconclusive(self, level: Level, code: str, block_id: int, position: int | None = None,
                     detail: str | None = None) -> None:
        self.findings.append(Finding(LEVELS[level], "inconclusive", code, block_id, position))
        self.missing.append({"level": level, "block_id": block_id, "reason": detail or code})
        self.unverifiable.add(block_id)

    def load(self, read: AuditRead, block_id: int) -> BlockBundle | None:
        """Lettura locale con cache; un errore del DB interrompe il rapporto."""
        if block_id in self.cache:
            return self.cache[block_id]
        if self.interrupted:
            raise _Interrupted()
        try:
            bundle = read.load_optional(block_id)
        except Exception as exc:
            self.interrupted = f"store_error:{type(exc).__name__}"
            raise _Interrupted() from exc
        self.cache[block_id] = bundle
        if bundle is not None:
            self.sources.add(bundle.header.source_id)
        return bundle

    def chain_hash(self, block_id: int) -> tuple[bool, bytes | None]:
        """(lettura riuscita, impronta) alla vista fissata; mai eccezioni."""
        if block_id in self.chain_hashes:
            return True, self.chain_hashes[block_id]
        if self.view is None or self.reader is None or self.chain_error:
            return False, None
        if block_id > self.view.last_id:
            return True, None  # oltre il contatore della vista: nessun riferimento
        try:
            value = self.reader.hash_at(self.view, block_id)
        except Exception as exc:  # RPC caduto o vista invalidata: stop alle letture
            self.chain_error = f"rpc_interrupted:{type(exc).__name__}"
            return False, None
        self.chain_hashes[block_id] = value
        return True, value

    # -- fasi ------------------------------------------------------------------------

    def snapshot(self) -> None:
        if self.reader is None:
            self.chain_error = "rpc_unavailable:no_reader"
            return
        try:
            self.view = self.reader.snapshot()
        except Exception as exc:
            self.chain_error = f"rpc_unavailable:{type(exc).__name__}"

    def validate_selection(self, read: AuditRead) -> dict[int, set[int]]:
        by_block: dict[int, set[int]] = {}
        for ref in self.request.selection:
            by_block.setdefault(ref.block_id, set()).add(ref.position)
        for block_id, positions in by_block.items():
            bundle = self.load(read, block_id)
            if bundle is None:
                raise AuditRequestInvalid(
                    "unknown_block", f"il blocco {block_id} non è nell'archivio locale")
            present = {r.position for r in bundle.records}
            if not positions <= present:
                bad = min(positions - present)
                raise AuditRequestInvalid(
                    "unknown_event", f"evento ({block_id}, {bad}) inesistente")
        return by_block

    def level1(self, read: AuditRead, by_block: dict[int, set[int]]) -> None:
        for block_id, positions in by_block.items():
            bundle = self.load(read, block_id)
            assert bundle is not None
            try:
                result = self.evidence.check_records(bundle)
            except Exception as exc:
                self.inconclusive("L1", f"check_failed:{type(exc).__name__}", block_id)
                continue
            for issue in result.issues:
                if issue.position is None or issue.position in positions:
                    self.anomaly("L1", issue.code, block_id, issue.position)
            self.checked["L1"].add(block_id)

    def level2(self, read: AuditRead, block_ids: Iterable[int]) -> None:
        for block_id in block_ids:
            bundle = self.load(read, block_id)
            assert bundle is not None
            prev, reason = self._expected_prev(read, block_id)
            try:
                if prev is None:
                    # Prerequisito mancante: si eseguono comunque gli altri controlli
                    # strutturali e firma, collegamento dichiarato come non verificabile.
                    result = self.evidence.check_structure(bundle, bundle.header.prev_hash)
                else:
                    result = self.evidence.check_structure(bundle, prev)
            except Exception as exc:
                self.inconclusive("L2", f"check_failed:{type(exc).__name__}", block_id)
                continue
            for issue in result.issues:
                self.anomaly("L2", issue.code, block_id, issue.position)
            if prev is None:
                self.inconclusive("L2", reason or "predecessor_missing", block_id)
            else:
                self.checked["L2"].add(block_id)

    def _expected_prev(self, read: AuditRead, block_id: int) -> tuple[bytes | None, str | None]:
        if block_id <= 1:
            return ZERO_HASH, None
        predecessor = self.load(read, block_id - 1)
        if predecessor is not None:
            return predecessor.block_hash, None
        if self.request.scope == "full":
            ok, value = self.chain_hash(block_id - 1)
            if ok and value is not None:
                return value, None  # riferimento on-chain del predecessore
        return None, "predecessor_missing"

    def coverage(self, read: AuditRead) -> None:
        req = self.request
        try:
            local = self._local_ids_paged(read)
        except Exception as exc:
            self.interrupted = f"store_error:{type(exc).__name__}"
            raise _Interrupted() from exc
        chain_last = self.view.last_id if self.view else 0
        if req.last is None:
            self.last = max([chain_last, *local, req.first - 1])
        chain_ids = range(req.first, min(self.last, chain_last) + 1)
        self.expected = sorted(set(chain_ids) | set(local))

    def _local_ids_paged(self, read: AuditRead) -> list[int]:
        """ID locali a pagine sotto la stessa esclusione (guida V3 p. 5).

        Le finestre coprono 1..last_id della vista on-chain; una lettura finale prende la
        coda locale non ancorata oltre l'ultimo ID del contratto, che resta piccola.
        """
        req = self.request
        chain_last = self.view.last_id if self.view else 0
        stop = chain_last if req.last is None else min(req.last, chain_last)
        ids: list[int] = []
        cursor = req.first
        while cursor <= stop:
            upper = min(cursor + ID_PAGE - 1, stop)
            ids.extend(read.local_ids(cursor, upper))
            cursor = upper + 1
        if req.last is None or req.last >= cursor:
            ids.extend(read.local_ids(cursor, req.last))
        return sorted(set(ids))

    def level3(self, read: AuditRead) -> None:
        if not self.expected:
            self.notes.add("empty_range")  # copertura zero: mai "verifica completa"
            return
        if self.view is None:
            for block_id in self.expected:
                self.inconclusive("L3", "rpc_unavailable", block_id, detail=self.chain_error)
            return
        for block_id in self.expected:
            bundle = self.load(read, block_id)
            ok, onchain = self.chain_hash(block_id)
            if not ok:
                self.inconclusive("L3", "rpc_unavailable", block_id, detail=self.chain_error)
                continue
            if bundle is None:
                if onchain is not None:
                    self.missing_local.append(block_id)
                    self.anomaly("L3", "missing_local_block", block_id)
                    self.checked["L3"].add(block_id)
                else:
                    self.inconclusive("L3", "no_onchain_reference", block_id)
                continue
            if onchain is None:
                code = "unconfirmed" if block_id > self.view.last_id else "no_onchain_reference"
                self.inconclusive("L3", code, block_id)
                continue
            try:
                rebuilt = self.evidence.rebuilt_hash(bundle)
            except Exception as exc:
                self.inconclusive("L3", f"rebuild_failed:{type(exc).__name__}", block_id)
                continue
            if rebuilt != onchain:
                self.anomaly("L3", "hash_mismatch", block_id)
            self.checked["L3"].add(block_id)

    # -- esito -----------------------------------------------------------------------

    def verdict(self, level: Level) -> LevelVerdict:
        if level == "L3" and self.request.scope == "local":
            return "not_requested"
        mine = [f for f in self.findings if f.level == LEVELS[level]]
        if any(f.verdict == "anomalous" for f in mine):
            return "anomalous"
        if mine or self.interrupted or not self.checked[level]:
            return "inconclusive"
        return "passed"


class _Interrupted(Exception):
    """Lettura locale fallita o prenotazione persa: il rapporto resta parziale."""


def _overall(verdicts: Iterable[LevelVerdict]) -> Verdict:
    values = set(verdicts)
    if "anomalous" in values:
        return "anomalous"
    if "inconclusive" in values:
        return "inconclusive"
    return "passed"


class RunAudit:
    def __init__(
        self,
        store: AuditStore,
        evidence: EvidenceDigest,
        reader: ChainReader | None,
        reports: ReportStore,
        trail: AuditTrail,
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
        new_id: Callable[[], str] = lambda: uuid.uuid4().hex,
    ) -> None:
        self._store = store
        self._evidence = evidence
        self._reader = reader
        self._reports = reports
        self._trail = trail
        self._clock = clock
        self._new_id = new_id

    def execute(self, actor: Admin | None, request: AuditRequest) -> dict[str, Any]:
        admin = authorize(actor)
        try:
            req = request.normalized()
        except AuditRequestInvalid as exc:
            self._trail.record(admin.login, "audit", "selection", "rejected", exc.code)
            raise
        target = f"blocks:{req.first}-{'' if req.last is None else req.last}"
        run = _Run(req, self._evidence, self._reader if req.scope == "full" else None)
        run.last = req.last if req.last is not None else max(r.block_id for r in req.selection)

        try:
            cycle = self._store.audit(req.mode)
            read = cycle.__enter__()
        except CycleBusy as exc:
            self._trail.record(admin.login, "audit", target, "busy", busy_reason(exc))
            raise
        checked_at = self._clock()
        try:
            self._collect(run, read)
        except BaseException as exc:
            suppress = cycle.__exit__(type(exc), exc, exc.__traceback__)
            if isinstance(exc, AuditRequestInvalid):
                self._trail.record(admin.login, "audit", target, "rejected", exc.code)
            if not suppress:
                raise
        else:
            try:
                cycle.__exit__(None, None, None)
            except Exception as exc:  # prenotazione persa al rilascio
                run.interrupted = run.interrupted or f"reservation_lost:{type(exc).__name__}"

        document = self._document(run, admin, checked_at)
        levels = document["levels"]
        detail = (f"report={document['report_id']}; scope={req.scope}; mode={req.mode}; "
                  + "; ".join(f"{k}={v}" for k, v in levels.items()))
        try:
            self._reports.save(document)
        except Exception as exc:
            self._trail.record(admin.login, "audit", target, "report_not_saved",
                               f"{detail}; {type(exc).__name__}")
            raise ReportNotSaved(document) from exc
        self._trail.record(admin.login, "audit", target, document["outcome"], detail)
        return document

    def _collect(self, run: _Run, read: AuditRead) -> None:
        req = run.request
        if req.scope == "full":
            run.snapshot()  # vista fissata prima delle letture locali
        try:
            by_block = run.validate_selection(read)
            run.level1(read, by_block)
            run.level2(read, sorted(by_block))
            if req.scope == "full":
                run.coverage(read)
                run.level3(read)
        except _Interrupted:
            pass

    def _document(self, run: _Run, admin: Admin, checked_at: datetime) -> dict[str, Any]:
        """Documento JSON nel formato del kit (shared/fixtures.json, voce ``inconclusive``).

        Campi del kit: report_id, scope, mode, range, source_id, admin_id, checked_at,
        selection, levels (L1/L2/L3 → esito), coverage (expected_ids, examined_ids,
        missing_ids, unchecked_ids), chain_view, findings (level numerico). Gli altri
        campi sono aggiunte compatibili dell'audit-log.
        """
        req = run.request
        verdicts = {lvl: run.verdict(lvl) for lvl in LEVELS}
        selected_blocks = sorted({r.block_id for r in req.selection})
        reasons = {lvl: sorted({f.code for f in run.findings if f.level == LEVELS[lvl]})
                   for lvl in LEVELS}
        if "empty_range" in run.notes:
            reasons["L3"] = sorted({*reasons["L3"], "empty_range"})
        if run.interrupted:
            for lvl in LEVELS:
                if verdicts[lvl] != "not_requested":
                    reasons[lvl] = sorted({*reasons[lvl], "audit_interrupted"})
        view = run.view
        full = req.scope == "full"
        complete = (full and view is not None and not run.chain_error and not run.interrupted
                    and bool(run.expected) and not run.unverifiable
                    and set(run.expected) <= run.checked["L3"])
        sources = sorted(run.sources)
        return {
            "report_id": self._new_id(),
            "version": REPORT_VERSION,
            "scope": req.scope,
            "mode": req.mode,
            "range": {"first": req.first, "last": run.last},
            "source_id": ", ".join(sources) if sources else None,
            "admin_id": admin.admin_id,  # account TrustLog, distinto dall'admin_id dichiarato
            "checked_by": admin.login,
            "checked_at": _iso(checked_at),
            "selection": [{"block_id": r.block_id, "position": r.position} for r in req.selection],
            "levels": verdicts,
            "coverage": {
                "expected_ids": run.expected if full else [],
                "examined_ids": sorted(run.checked["L1"] | run.checked["L2"]),
                "missing_ids": sorted(run.missing_local),
                "unchecked_ids": sorted(run.unverifiable),
                "checked_ids": sorted(run.checked["L3"]),
                "complete": complete,
            },
            "chain_view": None if view is None else {
                "chain_id": view.chain_id, "contract": view.contract, "height": view.height,
                "block_ref": view.block_ref, "last_id": view.last_id,
            },
            "findings": [
                {"level": f.level, "verdict": f.verdict, "code": f.code,
                 "block_id": f.block_id, "position": f.position}
                for f in run.findings
            ],
            # Aggiunte audit-log
            "requested": {"first": req.first, "last": req.last},
            "source_ids": sources,
            "selected_blocks": selected_blocks,
            "block_ids": sorted({*selected_blocks, *run.expected, *run.missing_local}),
            "level_reasons": reasons,
            "chain_error": run.chain_error if full else None,
            "missing_checks": run.missing,
            "interrupted": run.interrupted,
            "limits": list(LIMITS),
            "outcome": _overall(v for v in verdicts.values() if v != "not_requested"),
        }


# ------------------------------------------------------------------------ consultazione

class EventCatalog(Protocol):
    """Letture admin consentite fuori dall'esclusione (riuso porte V2 + list_blocks)."""

    def list_blocks(
        self, *, source_id: str | None, first: int | None, last: int | None,
        offset: int, limit: int,
    ) -> list[dict[str, Any]]: ...

    def load(self, block_id: int) -> BlockBundle: ...


class ListEvents:
    def __init__(self, catalog: EventCatalog) -> None:
        self._catalog = catalog

    def execute(
        self,
        actor: Admin | None,
        *,
        source_id: str | None = None,
        submission_id: str | None = None,
        block_id: int | None = None,
        offset: int = 0,
        limit: int = 50,
    ) -> dict[str, Any]:
        authorize(actor)
        if offset < 0:
            raise AuditRequestInvalid("invalid_offset", "offset ≥ 0")
        if not 1 <= limit <= EVENTS_MAX_LIMIT:
            raise AuditRequestInvalid("invalid_limit", f"limit tra 1 e {EVENTS_MAX_LIMIT}")
        if block_id is not None and not 1 <= block_id <= MAX_BLOCK_ID:
            raise AuditRequestInvalid("invalid_block_id", "block_id ≥ 1")

        blocks = [b for b in self._blocks(source_id, block_id)
                  if submission_id is None or b["submission_id"] == submission_id]
        total = sum(int(b["event_count"]) for b in blocks)
        items: list[dict[str, Any]] = []
        start = 0  # indice globale del primo evento del blocco corrente
        for meta in blocks:
            count = int(meta["event_count"])
            end = start + count
            if end > offset and start < offset + limit:
                items.extend(self._items(meta, max(0, offset - start),
                                         min(count, offset + limit - start)))
            start = end
            if start >= offset + limit:
                break
        return {"items": items, "total": total, "offset": offset, "limit": limit}

    def _blocks(self, source_id: str | None, block_id: int | None) -> list[Mapping[str, Any]]:
        out: list[Mapping[str, Any]] = []
        page = 0
        while True:
            rows = self._catalog.list_blocks(
                source_id=source_id, first=block_id, last=block_id,
                offset=page * LIST_PAGE, limit=LIST_PAGE,
            )
            out.extend(rows)
            if len(rows) < LIST_PAGE:
                return sorted(out, key=lambda r: int(r["block_id"]))
            page += 1

    def _items(self, meta: Mapping[str, Any], lo: int, hi: int) -> list[dict[str, Any]]:
        try:
            bundle = self._catalog.load(int(meta["block_id"]))
        except LookupError:
            return []  # blocco rimosso tra elenco e lettura: lo segnala l'audit, non l'elenco
        h = bundle.header
        return [
            {
                "block_id": h.block_id,
                "position": r.position,
                "event_id": r.event_id,
                "timestamp": _iso(r.timestamp),
                "declared_admin_id": r.admin_id,
                "action_type": r.action_type,
                "metadata": r.metadata,
                "source_id": h.source_id,
                "submission_id": h.submission_id,
                "anchor_status": meta.get("anchor_status"),
            }
            for r in bundle.records[lo:hi]
        ]


__all__ = [
    "AuditForbidden", "AuditRequest", "AuditRequestInvalid", "AuditUnauthorized",
    "CheckResult", "EventCatalog", "EventRef", "ListEvents", "ReportNotSaved", "RunAudit",
    "authorize",
]
