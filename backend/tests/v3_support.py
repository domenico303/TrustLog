"""Supporto ai test audit-log V3: harness V2 in memoria + fake delle porte V3.

Nessun PostgreSQL, chiave reale o rete. Credenziali fittizie.
"""

from __future__ import annotations

import itertools
from dataclasses import dataclass, fields, replace
from datetime import UTC, datetime, timedelta

from app.adapters.api import v3_verify
from app.domain.v2 import EventV2, SubmissionV2
from app.infrastructure.bootstrap import Container
from app.infrastructure.v3_audit_wiring import V3AuditComponents, install, simulated_v3_audit
from app.infrastructure.v3_simulated import (
    InMemoryAuditStore,
    InMemoryReportStore,
    SimulatedChainReader,
    delete_block,
)
from app.main import create_app
from tests.v2_support import Harness, make_harness


@dataclass
class V3Harness:
    v2: Harness
    v3: V3AuditComponents
    store: InMemoryAuditStore
    reader: SimulatedChainReader
    reports: InMemoryReportStore

    @property
    def db(self):
        return self.v2.db

    @property
    def gateway(self):
        return self.v2.gateway

    @property
    def admin(self):
        return self.v2.components.auth._store.by_login("demo-admin")

    def app(self):
        # Funziona sia sul branch (router non registrato in app.main) sia dopo
        # l'integrazione di Domenico (Container.v3_audit e router già presenti).
        integrated = "v3_audit" in {f.name for f in fields(Container)}
        extra = {"v3_audit": self.v3} if integrated else {}
        container = Container(register_log=None, close=lambda: None,
                              v2=self.v2.components, **extra)
        app = create_app(app_env="production", container_factory=lambda: container)
        if not any(getattr(r, "path", "") == "/api/v3/admin/audits" for r in app.routes):
            app.include_router(v3_verify.router)
        if not integrated:
            install(app, self.v3)
        return app

    def submit(self, n: int, events: int = 2):
        sub = SubmissionV2("pam-demo", f"v2-{n:03d}", tuple(
            EventV2(f"e{i + 1}", datetime(2026, 11, 30, 9, i, tzinfo=UTC), "ext-17",
                    "login" if i % 2 == 0 else "logout", {"step": i}, {"host": "pam01"})
            for i in range(events)))
        return self.v2.components.acquisition.submit(sub)

    def confirmed_blocks(self, count: int, events=(2, 3, 2)):
        for n, size in zip(range(1, count + 1), itertools.cycle(events)):
            self.submit(n, size)
            assert self.v2.worker.run_once() == "confirmed"

    def fail_next_anchor(self, n: int):
        """Nuovo blocco ``n`` con ancoraggio fallito definitivamente (5 tentativi)."""
        self.submit(n)
        self.gateway.fail_broadcasts = 5
        for _ in range(5):
            assert self.v2.worker.run_once() == "retry"
            self.v2.clock.advance(31)
        assert self.db.state.jobs[n].status == "failed"

    def delete(self, block_id: int):
        delete_block(self.db, block_id)

    def tamper(self, block_id: int, **header_or_bundle):
        bundle = self.db.blocks.load(block_id)
        self.db.tamper(block_id, replace(bundle, **header_or_bundle))


def make_v3_harness(**kw) -> V3Harness:
    h = make_harness(**kw)
    v3, store, reader, reports = simulated_v3_audit(
        h.components, h.db, h.evidence, h.gateway, clock=h.clock)
    return V3Harness(h, v3, store, reader, reports)


def later(h: V3Harness, hours: float) -> None:
    h.v2.clock.now += timedelta(hours=hours)
