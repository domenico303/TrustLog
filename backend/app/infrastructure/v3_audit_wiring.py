"""Composizione dell'audit V3 (feature/audit-log-v3).

Il bootstrap comune e la registrazione dei router sono di Domenico (guida V3 p. 3):
questo modulo offre le funzioni che il composition root chiama, senza toccarlo.

Collegamento atteso in ``app.main`` / ``app.infrastructure.bootstrap`` (vedi
``docs/v3_audit_log.md``)::

    from app.adapters.api import v3_verify
    from app.infrastructure.v3_audit_wiring import install, postgres_v3_audit
    app.include_router(v3_verify.router)
    # nel lifespan, dopo app.state.v2 = container.v2:
    install(app, postgres_v3_audit(container.v2, pool))

La factory del lettore on-chain non esegue I/O RPC all'avvio: ``LazyChainReader``
la invoca alla prima verifica completa e traduce ogni errore in ``ChainUnavailable``,
quindi login, consultazione locale e rapporti parziali restano utilizzabili.
"""

from __future__ import annotations

import importlib
import os
import threading
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from app.adapters.api.v2_context import V2Components
from app.application.ports.inbound import VerifyIntegrityPort
from app.application.ports.v2 import BlockStore
from app.application.ports.v3 import (
    AuditStore,
    ChainReader,
    ChainView,
    EvidenceDigest,
    ReportStore,
)
from app.application.use_cases.v3_audit import EventCatalog, ListEvents, RunAudit
from app.domain.v2 import BlockBundle

DEFAULT_AUDIT_STORE_FACTORY = "app.adapters.persistence.v3_audit:build_audit_store"
DEFAULT_LIST_BLOCKS = "app.adapters.persistence.v3_audit:list_blocks"
DEFAULT_REPORT_STORE_FACTORY = "app.adapters.persistence.v3_reports:PostgresReportStore"
DEFAULT_EVIDENCE_DIGEST_FACTORY = "app.adapters.cryptography.v3_evidence:build_evidence_digest"
DEFAULT_CHAIN_READER_FACTORY = "app.adapters.blockchain.v3_reader:build_chain_reader"


class ChainUnavailable(RuntimeError):
    """Lettore on-chain non costruibile: il caso d'uso rende L3 inconclusivo."""


@dataclass(frozen=True)
class V3AuditComponents:
    run_audit: VerifyIntegrityPort
    events: ListEvents
    reports: ReportStore


def _resolve(spec: str) -> Callable[..., Any]:
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise RuntimeError(f"factory non valida (atteso modulo:funzione): {spec}")
    return getattr(importlib.import_module(module_name), attr)


class LazyChainReader:
    """Costruisce il lettore reale alla prima ``snapshot()``; mai I/O all'avvio."""

    def __init__(self, factory: Callable[[], ChainReader]) -> None:
        self._factory = factory
        self._reader: ChainReader | None = None
        self._lock = threading.Lock()

    def _get(self) -> ChainReader:
        with self._lock:
            if self._reader is None:
                try:
                    self._reader = self._factory()
                except Exception as exc:
                    raise ChainUnavailable(f"lettore on-chain non disponibile: {exc}") from exc
            return self._reader

    def snapshot(self) -> ChainView:
        return self._get().snapshot()

    def hash_at(self, view: ChainView, block_id: int) -> bytes | None:
        return self._get().hash_at(view, block_id)


class BlockListCatalog:
    """``EventCatalog`` sopra ``list_blocks(pool, ...)`` di Database e ``BlockStore.load`` V2."""

    def __init__(self, pool: Any, list_blocks: Callable[..., list[dict[str, Any]]],
                 blocks: BlockStore) -> None:
        self._pool = pool
        self._list_blocks = list_blocks
        self._blocks = blocks

    def list_blocks(self, *, source_id: str | None, first: int | None, last: int | None,
                    offset: int, limit: int) -> list[dict[str, Any]]:
        return self._list_blocks(self._pool, source_id=source_id, first=first, last=last,
                                 offset=offset, limit=limit)

    def load(self, block_id: int) -> BlockBundle:
        return self._blocks.load(block_id)


def build_v3_audit(
    v2: V2Components,
    *,
    store: AuditStore,
    evidence: EvidenceDigest,
    reader: ChainReader | None,
    reports: ReportStore,
    catalog: EventCatalog,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    new_id: Callable[[], str] | None = None,
) -> V3AuditComponents:
    kwargs = {"new_id": new_id} if new_id else {}
    return V3AuditComponents(
        run_audit=RunAudit(store, evidence, reader, reports, v2.audit, clock=clock, **kwargs),
        events=ListEvents(catalog),
        reports=reports,
    )


def postgres_v3_audit(
    v2: V2Components, pool: Any, environ: Mapping[str, str] | None = None
) -> V3AuditComponents:
    """Adattatori reali dei tre branch, risolti per nome (import solo qui)."""
    env = os.environ if environ is None else environ
    from app.adapters.persistence.v2_blocks import PostgresBlockStore

    store = _resolve(env.get("TRUSTLOG_V3_AUDIT_STORE_FACTORY", DEFAULT_AUDIT_STORE_FACTORY))(pool)
    reports = _resolve(env.get("TRUSTLOG_V3_REPORT_STORE_FACTORY", DEFAULT_REPORT_STORE_FACTORY))(pool)
    list_blocks = _resolve(env.get("TRUSTLOG_V3_LIST_BLOCKS", DEFAULT_LIST_BLOCKS))
    evidence = _resolve(
        env.get("TRUSTLOG_V3_EVIDENCE_FACTORY", DEFAULT_EVIDENCE_DIGEST_FACTORY))()
    reader_spec = env.get("TRUSTLOG_V3_CHAIN_READER_FACTORY", DEFAULT_CHAIN_READER_FACTORY)
    reader = LazyChainReader(lambda: _resolve(reader_spec)())
    catalog = BlockListCatalog(pool, list_blocks, PostgresBlockStore(pool))
    return build_v3_audit(v2, store=store, evidence=evidence, reader=reader,
                          reports=reports, catalog=catalog)


def simulated_v3_audit(v2: V2Components, db, evidence_service, gateway,
                       clock: Callable[[], datetime] = lambda: datetime.now(UTC)):
    """Profilo di sviluppo: stessi oggetti in memoria della V2 simulata."""
    from app.infrastructure.v3_simulated import (
        InMemoryAuditStore,
        InMemoryEventCatalog,
        InMemoryReportStore,
        SimulatedChainReader,
        SimulatedEvidenceDigest,
    )

    store = InMemoryAuditStore(db)
    reader = SimulatedChainReader(gateway)
    reports = InMemoryReportStore()
    components = build_v3_audit(
        v2, store=store, evidence=SimulatedEvidenceDigest(evidence_service), reader=reader,
        reports=reports, catalog=InMemoryEventCatalog(db), clock=clock,
    )
    return components, store, reader, reports


def install(app, components: V3AuditComponents) -> None:
    app.state.v3_audit = components
