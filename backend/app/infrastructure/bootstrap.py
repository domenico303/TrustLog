"""Composition root: creates the PostgreSQL pool and wires adapters to use cases.

Environment of the ``backend`` service (compose.yaml):

* ``PGHOST``, ``PGPORT``, ``PGDATABASE``, ``PGUSER``: required;
* the password is read from the Docker secret ``/run/secrets/db_password``;
  the path can be overridden with ``DB_PASSWORD_FILE`` (useful outside
  Docker).

V2 (see ``V2Settings`` for every variable):

* ``TRUSTLOG_SOURCE_ID`` (default ``pam-demo``) and the secret
  ``/run/secrets/source_api_key`` (``TRUSTLOG_SOURCE_API_KEY_FILE``);
* feature/database stores ``PostgresAdminStore``, ``PostgresBlockStore`` and
  ``PostgresAnchorStore``, all built on the same ``ConnectionPool``;
* ``EvidenceService`` (feature/security) and ``AnchorGateway`` (feature/blockchain)
  from zero-argument factories named by ``TRUSTLOG_EVIDENCE_FACTORY`` and
  ``TRUSTLOG_GATEWAY_FACTORY``;
* ``TRUSTLOG_ADAPTERS=simulated`` (only with ``APP_ENV=development``) runs the whole
  V2 flow on in-memory test doubles, without PostgreSQL, keys or network.

psycopg and the adapters of the other branches are imported only inside the
functions that build them: the rest of the backend and the use-case tests do not
need the driver or those branches installed.
"""

from __future__ import annotations

import importlib
import logging
import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from psycopg_pool import ConnectionPool
    from app.infrastructure.v3_audit_wiring import V3AuditComponents

from app.adapters.api.v2_context import CookiePolicy, SourceCredential, V2Components
from app.application.ports.register_log import RegisterLogPort
from app.application.ports.v2 import (
    AdminStore,
    AnchorGateway,
    AnchorStore,
    BlockStore,
    EvidenceService,
)
from app.application.use_cases.register_log import RegisterLogUseCase
from app.application.use_cases.v2_acquisition import SubmitSubmissionV2
from app.application.use_cases.v2_admin_auth import (
    AdminAuthentication,
    LoginThrottle,
    PasswordHasher,
)
from app.application.use_cases.v2_anchor_worker import AnchorWorker, WorkerLoop
from app.application.use_cases.v2_audit_trail import LoggingAuditTrail
from app.application.use_cases.v2_integrity import (
    AdminConsole,
    AnchorInfoQuery,
    VerifyIntegrity,
)

log = logging.getLogger("trustlog.bootstrap")

DEFAULT_PASSWORD_FILE = "/run/secrets/db_password"
REQUIRED_PG_VARIABLES = ("PGHOST", "PGPORT", "PGDATABASE", "PGUSER")
POOL_OPEN_TIMEOUT_SECONDS = 30.0


class ConfigurationError(RuntimeError):
    """Missing or invalid configuration at backend startup."""


@dataclass(frozen=True)
class Container:
    """Objects built at startup plus the function that releases resources.

    ``register_log`` serves the V1 test route and is built only with
    ``APP_ENV=development``; ``v2`` holds everything the V2 routes need.
    """

    register_log: RegisterLogPort | None
    close: Callable[[], None]
    v2: V2Components | None = None
    pool: ConnectionPool | None = None
    v3_audit: V3AuditComponents | None = None


def read_secret(path: str | os.PathLike[str]) -> str:
    """Read a secret, removing only the final line ending (LF or CRLF).

    Spaces and any other characters are kept: they are part of the password.

    The file is read as bytes: ``Path.read_text`` applies universal newlines
    and would silently turn a ``\\r`` inside the password into ``\\n``.

    The PostgreSQL image sets the password from the same file in two steps:
    ``$(< file)`` strips every trailing LF, then ``initdb --pwfile`` reads
    only the first line and strips its trailing CR/LF characters. So a final
    LF or CRLF gives the same password on both sides. A line break left
    after removing the final one (e.g. ``pw\\n\\n`` or ``a\\nb``) is
    rejected: there the two passwords would differ and the backend would
    fail with an authentication error that is hard to trace back to the
    file.
    """
    try:
        raw = Path(path).read_bytes()
    except OSError as exc:
        raise ConfigurationError(f"cannot read secret {path}: {exc}") from exc
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ConfigurationError(f"secret {path} is not valid UTF-8") from exc
    if value.endswith("\r\n"):
        value = value[:-2]
    elif value.endswith("\n"):
        value = value[:-1]
    if not value:
        raise ConfigurationError(f"secret {path} is empty")
    if "\n" in value or "\r" in value:
        raise ConfigurationError(
            f"secret {path} must be a single line (only one final line ending is allowed)"
        )
    return value


def pg_connection_kwargs(environ: Mapping[str, str]) -> dict[str, Any]:
    """Connection parameters from the PG variables and the password secret."""
    missing = [name for name in REQUIRED_PG_VARIABLES if not environ.get(name)]
    if missing:
        raise ConfigurationError(
            "missing environment variables: " + ", ".join(missing)
        )
    try:
        port = int(environ["PGPORT"])
    except ValueError as exc:
        raise ConfigurationError(f"invalid PGPORT: {environ['PGPORT']!r}") from exc
    return {
        "host": environ["PGHOST"],
        "port": port,
        "dbname": environ["PGDATABASE"],
        "user": environ["PGUSER"],
        "password": read_secret(environ.get("DB_PASSWORD_FILE", DEFAULT_PASSWORD_FILE)),
    }


def open_pool(connection_kwargs: Mapping[str, Any], max_size: int = 4):
    """Open a ``psycopg_pool.ConnectionPool`` and wait for the first connection."""
    from psycopg_pool import ConnectionPool

    pool = ConnectionPool(
        kwargs=dict(connection_kwargs),
        min_size=1,
        max_size=max_size,
        name="trustlog",
        open=False,
    )
    pool.open(wait=True, timeout=POOL_OPEN_TIMEOUT_SECONDS)
    return pool


# ---------------------------------------------------------------------------- V2

DEFAULT_SOURCE_KEY_FILE = "/run/secrets/source_api_key"
DEFAULT_EVIDENCE_FACTORY = "app.infrastructure.bootstrap:build_evidence_service"
DEFAULT_GATEWAY_FACTORY = "app.infrastructure.bootstrap:build_anchor_gateway"
V2_POOL_MAX_SIZE = 10


def _flag(environ: Mapping[str, str], name: str, default: bool) -> bool:
    raw = environ.get(name)
    if raw is None:
        return default
    value = raw.strip().lower()
    if value in ("1", "true", "on", "yes"):
        return True
    if value in ("0", "false", "off", "no"):
        return False
    raise ConfigurationError(f"{name}: invalid boolean {raw!r}")


def _number(environ: Mapping[str, str], name: str, default: str, kind: type = float):
    raw = environ.get(name, default)
    try:
        value = kind(raw)
    except ValueError as exc:
        raise ConfigurationError(f"{name}: invalid number {raw!r}") from exc
    if value <= 0:
        raise ConfigurationError(f"{name} must be positive")
    return value


@dataclass(frozen=True)
class V2Settings:
    """V2 configuration. Variable names in ``from_environ``; no secret values here."""

    app_env: str = "production"
    source_id: str = "pam-demo"
    source_api_key_file: str = DEFAULT_SOURCE_KEY_FILE
    adapters: str = "postgres"
    evidence_factory: str = DEFAULT_EVIDENCE_FACTORY
    gateway_factory: str = DEFAULT_GATEWAY_FACTORY
    worker: bool = True
    worker_interval: float = 5.0
    worker_poll: float = 5.0
    session_ttl: timedelta = timedelta(hours=8)
    cookie_secure: bool = True
    dev_admin: str | None = None
    dev_admin_password_file: str | None = None

    @classmethod
    def from_environ(cls, environ: Mapping[str, str]) -> V2Settings:
        settings = cls(
            app_env=environ.get("APP_ENV", "") or "production",
            source_id=environ.get("TRUSTLOG_SOURCE_ID", "pam-demo"),
            source_api_key_file=environ.get(
                "TRUSTLOG_SOURCE_API_KEY_FILE", DEFAULT_SOURCE_KEY_FILE
            ),
            adapters=environ.get("TRUSTLOG_ADAPTERS", "postgres"),
            evidence_factory=environ.get("TRUSTLOG_EVIDENCE_FACTORY", DEFAULT_EVIDENCE_FACTORY),
            gateway_factory=environ.get("TRUSTLOG_GATEWAY_FACTORY", DEFAULT_GATEWAY_FACTORY),
            worker=_flag(environ, "TRUSTLOG_WORKER", True),
            worker_interval=_number(environ, "TRUSTLOG_WORKER_INTERVAL", "5"),
            worker_poll=_number(environ, "TRUSTLOG_WORKER_POLL", "5"),
            session_ttl=timedelta(
                minutes=_number(environ, "TRUSTLOG_SESSION_TTL_MINUTES", "480", int)
            ),
            cookie_secure=_flag(environ, "TRUSTLOG_COOKIE_SECURE", True),
            dev_admin=environ.get("TRUSTLOG_DEV_ADMIN") or None,
            dev_admin_password_file=environ.get("TRUSTLOG_DEV_ADMIN_PASSWORD_FILE") or None,
        )
        settings.validate()
        return settings

    def validate(self) -> None:
        if not self.source_id:
            raise ConfigurationError("TRUSTLOG_SOURCE_ID must not be empty")
        if self.adapters not in ("postgres", "simulated"):
            raise ConfigurationError("TRUSTLOG_ADAPTERS must be postgres or simulated")
        if self.adapters == "simulated" and self.app_env != "development":
            raise ConfigurationError("simulated adapters are allowed only with APP_ENV=development")
        if not self.cookie_secure and self.app_env != "development":
            raise ConfigurationError(
                "TRUSTLOG_COOKIE_SECURE=false is allowed only with APP_ENV=development"
            )


def load_factory(spec: str) -> Callable[[], object]:
    """Resolve ``module:callable``; the callable takes no arguments."""
    module_name, _, attr = spec.partition(":")
    if not module_name or not attr:
        raise ConfigurationError(f"invalid factory (expected module:callable): {spec}")
    try:
        factory = getattr(importlib.import_module(module_name), attr)
    except (ImportError, AttributeError) as exc:
        raise ConfigurationError(f"factory not available: {spec} ({exc})") from exc
    if not callable(factory):
        raise ConfigurationError(f"factory is not callable: {spec}")
    return factory


@dataclass(frozen=True)
class V2Ports:
    blocks: BlockStore
    anchors: AnchorStore
    admins: AdminStore
    evidence: EvidenceService
    gateway: AnchorGateway | None
    anchor_info: AnchorInfoQuery | None = None


def build_anchor_gateway():
    import os

    from app.adapters.blockchain.sepolia import SepoliaAnchorGateway

    settings = V2Settings.from_environ(os.environ)
    return SepoliaAnchorGateway.from_env(read_only=not settings.worker)


def build_evidence_service():
    import os
    from pathlib import Path

    from app.adapters.cryptography.v2 import KeyStoreAdapter
    from app.domain.evidence import BlockEvidence

    def read_key(variable: str, filename: str) -> bytes:
        path = Path(os.environ.get(variable, f"/run/secrets/{filename}"))
        raw = path.read_bytes()
        if len(raw) == 32:
            return raw

        # A text file may end in a newline. Preserve binary keys exactly.
        encoded = raw.rstrip(b"\r\n")
        if len(encoded) == 64 and all(c in b"0123456789abcdefABCDEF" for c in encoded):
            return bytes.fromhex(encoded.decode("ascii"))
        raise ValueError(f"{variable}: expected 32 raw bytes or 64 hex digits")

    keys = KeyStoreAdapter(
        aes_key=read_key("TRUSTLOG_AES_KEY_FILE", "aes_key"),
        signing_seed=read_key("TRUSTLOG_SIGNING_SEED_FILE", "signing_seed"),
        trusted_public_key=read_key("TRUSTLOG_TRUSTED_PUBLIC_KEY_FILE", "trusted_public_key"),
    )
    return BlockEvidence(keys)


def postgres_ports(settings: V2Settings, pool) -> V2Ports:
    # Adapters delivered by feature/database (commit 14be765).
    from app.adapters.persistence.v2 import PostgresAdminStore
    from app.adapters.persistence.v2_anchors import PostgresAnchorStore
    from app.adapters.persistence.v2_blocks import PostgresBlockStore

    anchors = PostgresAnchorStore(pool)
    if settings.worker:
        gateway = load_factory(settings.gateway_factory)()
    else:
        gateway = _optional_gateway(settings)
    return V2Ports(
        blocks=PostgresBlockStore(pool),
        anchors=anchors,
        admins=PostgresAdminStore(pool),
        evidence=load_factory(settings.evidence_factory)(),
        gateway=gateway,
        # Optional: if the anchor store exposes anchor_info(block_id), the console shows
        # the persisted state; otherwise what the worker saw in this process.
        anchor_info=anchors if callable(getattr(anchors, "anchor_info", None)) else None,
    )


def _optional_gateway(settings: V2Settings) -> AnchorGateway | None:
    try:
        return load_factory(settings.gateway_factory)()
    except (ConfigurationError, ValueError, OSError) as exc:
        log.warning("Optional anchor gateway unavailable (%s)", type(exc).__name__)
        return None


def simulated_ports() -> V2Ports:
    from app.infrastructure.simulated import (
        InMemoryPersistence,
        SimulatedAnchorGateway,
        SimulatedEvidenceService,
    )

    db = InMemoryPersistence()
    return V2Ports(
        db.blocks,
        db.anchors,
        db.admins,
        SimulatedEvidenceService(),
        SimulatedAnchorGateway(confirmations_needed=2),
        anchor_info=db.anchors,
    )


def build_v2_components(
    settings: V2Settings,
    ports: V2Ports,
    api_key: str,
    hasher: PasswordHasher | None = None,
    clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    sleep: Callable[[float], object] | None = None,
) -> V2Components:
    if hasher is None:
        from app.infrastructure.passwords import Argon2idPasswordHasher

        hasher = Argon2idPasswordHasher()
    audit = LoggingAuditTrail()
    worker = None
    if settings.worker:
        if ports.gateway is None:
            raise ConfigurationError("TRUSTLOG_WORKER=on needs an AnchorGateway")
        worker = AnchorWorker(
            ports.blocks, ports.anchors, ports.evidence, ports.gateway,
            clock=clock, sleep=sleep, poll_interval=settings.worker_poll,
        )
    verify = VerifyIntegrity(ports.blocks, ports.evidence, audit)
    return V2Components(
        credential=SourceCredential(settings.source_id, api_key),
        acquisition=SubmitSubmissionV2(ports.blocks, ports.evidence, clock=clock),
        auth=AdminAuthentication(
            ports.admins, hasher, audit,
            throttle=LoginThrottle(clock=clock),
            session_ttl=settings.session_ttl,
            clock=clock,
        ),
        console=AdminConsole(verify, worker, ports.gateway, audit, ports.anchor_info),
        audit=audit,
        cookies=CookiePolicy(
            secure=settings.cookie_secure, max_age=int(settings.session_ttl.total_seconds())
        ),
        worker=worker,
        worker_loop=WorkerLoop(worker, settings.worker_interval) if worker else None,
    )


def build_container(environ: Mapping[str, str] | None = None) -> Container:
    """V2: pool -> Postgres stores + evidence + gateway -> V2 use cases and worker.

    V1 (``APP_ENV=development`` only): pool -> PostgresAuditLogRepository ->
    RegisterLogUseCase for the test route.
    """
    environ = os.environ if environ is None else environ
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    settings = V2Settings.from_environ(environ)
    api_key = read_secret(settings.source_api_key_file)

    if settings.adapters == "simulated":
        log.warning("SIMULATED ADAPTERS: development profile, no real evidence")
        v2 = build_v2_components(settings, simulated_ports(), api_key)
        if settings.dev_admin and settings.dev_admin_password_file:
            v2.auth.create_admin(settings.dev_admin, read_secret(settings.dev_admin_password_file))
        return Container(register_log=None, close=lambda: None, v2=v2)

    pool = open_pool(pg_connection_kwargs(environ), max_size=V2_POOL_MAX_SIZE)
    try:
        register_log = None
        if settings.app_env == "development":
            # Adapter delivered by feature/database (V1).
            from app.adapters.persistence.postgres_audit_log_repository import (
                PostgresAuditLogRepository,
            )

            register_log = RegisterLogUseCase(PostgresAuditLogRepository(pool))
        from app.infrastructure.v3_audit_wiring import postgres_v3_audit

        v2 = build_v2_components(settings, postgres_ports(settings, pool), api_key)
        v3 = postgres_v3_audit(v2, pool, environ)
    except BaseException:
        pool.close()
        raise
    return Container(register_log=register_log, close=pool.close, v2=v2, pool=pool, v3_audit=v3)
