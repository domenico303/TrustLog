"""Shared support for the audit-log V2 tests: in-memory ports, controllable clock.

No PostgreSQL, keys or network: the ports of the other branches are replaced by the
simulated adapters of ``app.infrastructure.simulated``. Credentials are dummies.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path

from argon2 import PasswordHasher as Argon2Hasher
from argon2 import Type

from app.adapters.api.v2_context import V2Components
from app.infrastructure.bootstrap import Container, V2Ports, V2Settings, build_v2_components
from app.infrastructure.passwords import Argon2idPasswordHasher
from app.infrastructure.simulated import (
    InMemoryPersistence,
    SimulatedAnchorGateway,
    SimulatedEvidenceService,
)
from app.main import create_app

FIXTURE = Path(__file__).parent / "fixtures" / "v2_contract_submission.json"
API_KEY = "test-source-key-" + "x" * 32  # dummy credential, tests only
ADMIN_LOGIN = "demo-admin"
ADMIN_PASSWORD = "correct horse battery staple"


class Clock:
    def __init__(self, start: datetime = datetime(2026, 11, 30, 10, 0, tzinfo=UTC)) -> None:
        self.now = start

    def __call__(self) -> datetime:
        return self.now

    def advance(self, seconds: float) -> None:
        self.now += timedelta(seconds=seconds)


def fast_hasher() -> Argon2idPasswordHasher:
    """Argon2id with a reduced cost, so the suite stays fast."""
    return Argon2idPasswordHasher(
        Argon2Hasher(time_cost=1, memory_cost=1024, parallelism=1, type=Type.ID)
    )


def fixture_body() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


@dataclass
class Harness:
    db: InMemoryPersistence
    evidence: SimulatedEvidenceService
    gateway: SimulatedAnchorGateway
    clock: Clock
    components: V2Components

    @property
    def worker(self):
        return self.components.worker

    def app(self, app_env: str = "production"):
        container = Container(register_log=None, close=lambda: None, v2=self.components)
        return create_app(app_env=app_env, container_factory=lambda: container)


def make_harness(confirmations: int = 0, worker: bool = True, with_admin: bool = True) -> Harness:
    clock = Clock()
    db = InMemoryPersistence(clock=clock)
    evidence = SimulatedEvidenceService()
    gateway = SimulatedAnchorGateway(confirmations_needed=confirmations)
    settings = V2Settings(
        app_env="development", adapters="simulated", worker=worker, cookie_secure=False
    )
    ports = V2Ports(db.blocks, db.anchors, db.admins, evidence, gateway, anchor_info=db.anchors)
    components = build_v2_components(
        settings, ports, API_KEY, hasher=fast_hasher(), clock=clock, sleep=clock.advance
    )
    components.worker_loop = None  # in tests the worker is driven with run_once()
    if with_admin:
        components.auth.create_admin(ADMIN_LOGIN, ADMIN_PASSWORD)
    return Harness(db, evidence, gateway, clock, components)
