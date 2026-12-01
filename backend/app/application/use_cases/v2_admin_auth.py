"""V2 administrative access: Argon2id passwords, opaque server-side sessions.

Audit-log generates the token and computes its digest; feature/database enforces
login uniqueness, expiry, revocation and the active flag (``AdminStore`` port). The
clear-text token is never stored: the database only sees SHA-256(token).
Console accounts are separate from the ``admin_id`` declared by the source in events.
"""

from __future__ import annotations

import hashlib
import re
import secrets
import threading
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Protocol

from app.application.ports.v2 import AdminStore
from app.application.use_cases.v2_audit_trail import AuditTrail
from app.domain.v2 import Admin

LOGIN_PATTERN = re.compile(r"[a-z0-9][a-z0-9._-]{0,62}", re.ASCII)
MIN_PASSWORD_LENGTH = 12
MAX_PASSWORD_LENGTH = 1024


class PasswordHasher(Protocol):
    def hash(self, password: str) -> str: ...
    def verify(self, password_hash: str, password: str) -> bool: ...


class InvalidCredentials(Exception):
    """Wrong credentials or disabled account: the external message stays generic."""


class LoginThrottled(Exception):
    def __init__(self, retry_after: int) -> None:
        super().__init__("too many attempts")
        self.retry_after = retry_after


@dataclass(frozen=True)
class SessionGrant:
    token: str
    admin: Admin
    expires_at: datetime


def normalize_login(login: str) -> str:
    value = login.strip().lower()
    if not LOGIN_PATTERN.fullmatch(value):
        raise ValueError("invalid login: 1-63 characters among a-z 0-9 . _ -")
    return value


def token_digest(token: str) -> bytes:
    return hashlib.sha256(token.encode("ascii")).digest()


class LoginThrottle:
    """Sliding-window limit on failed attempts, per login and per client address.

    Process memory is enough for the single-instance V2 backend.
    """

    def __init__(
        self,
        max_failures: int = 5,
        window: timedelta = timedelta(minutes=15),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._max = max_failures
        self._window = window
        self._clock = clock
        self._lock = threading.Lock()
        self._failures: dict[str, deque[datetime]] = defaultdict(deque)

    @staticmethod
    def _keys(login: str, client: str) -> tuple[str, str]:
        return (f"login:{login}", f"client:{client}")

    def _prune(self, key: str, now: datetime) -> deque[datetime]:
        bucket = self._failures[key]
        while bucket and now - bucket[0] >= self._window:
            bucket.popleft()
        return bucket

    def check(self, login: str, client: str) -> None:
        now = self._clock()
        with self._lock:
            for key in self._keys(login, client):
                bucket = self._prune(key, now)
                if len(bucket) >= self._max:
                    wait = self._window - (now - bucket[0])
                    raise LoginThrottled(max(1, int(wait.total_seconds()) + 1))

    def failure(self, login: str, client: str) -> None:
        now = self._clock()
        with self._lock:
            for key in self._keys(login, client):
                self._prune(key, now).append(now)

    def success(self, login: str) -> None:
        with self._lock:
            self._failures.pop(f"login:{login}", None)


class AdminAuthentication:
    def __init__(
        self,
        store: AdminStore,
        hasher: PasswordHasher,
        audit: AuditTrail,
        throttle: LoginThrottle | None = None,
        session_ttl: timedelta = timedelta(hours=8),
        clock: Callable[[], datetime] = lambda: datetime.now(UTC),
    ) -> None:
        self._store = store
        self._hasher = hasher
        self._audit = audit
        self._clock = clock
        self._throttle = throttle or LoginThrottle(clock=clock)
        self._ttl = session_ttl
        # Dummy hash: an unknown login costs as much time as a known one.
        self._dummy_hash = hasher.hash(secrets.token_urlsafe(24))

    def create_admin(self, login: str, password: str) -> Admin:
        normalized = normalize_login(login)
        if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
            raise ValueError(f"the password must have at least {MIN_PASSWORD_LENGTH} characters")
        admin = self._store.create_admin(normalized, self._hasher.hash(password))
        self._audit.record("cli", "create_admin", f"admin:{normalized}", "ok")
        return admin

    def login(
        self, login: str, password: str, client: str, previous_token: str | None = None
    ) -> SessionGrant:
        try:
            normalized = normalize_login(login)
        except ValueError:
            normalized = ""
        key = normalized or "<invalid>"
        self._throttle.check(key, client)
        admin = self._store.by_login(normalized) if normalized else None
        if len(password) > MAX_PASSWORD_LENGTH:
            password_ok = False
        elif admin is None:
            self._hasher.verify(self._dummy_hash, password)
            password_ok = False
        else:
            password_ok = self._hasher.verify(admin.password_hash, password)
        if admin is None or not password_ok or not admin.active:
            self._throttle.failure(key, client)
            if admin is None:
                reason = "unknown_login"
            else:
                reason = "bad_password" if not password_ok else "inactive"
            self._audit.record(key, "login", f"client:{client}", "denied", reason)
            raise InvalidCredentials()
        # Rotation: every login issues a new token and revokes the one presented.
        if previous_token and previous_token.isascii():
            self._store.revoke_session(token_digest(previous_token))
        token = secrets.token_urlsafe(32)
        expires_at = self._clock() + self._ttl
        self._store.open_session(admin.admin_id, token_digest(token), expires_at)
        self._throttle.success(key)
        self._audit.record(admin.login, "login", f"client:{client}", "ok")
        return SessionGrant(token, admin, expires_at)

    def resolve(self, token: str | None) -> Admin | None:
        if not token or len(token) > 256 or not token.isascii():
            return None
        return self._store.resolve_session(token_digest(token), self._clock())

    def logout(self, token: str | None, actor: str) -> None:
        if not token or not token.isascii():
            return
        self._store.revoke_session(token_digest(token))
        self._audit.record(actor, "logout", "session", "ok")
