from datetime import datetime

from psycopg_pool import ConnectionPool

from app.domain.v2 import Admin


class PostgresAdminStore:
    def __init__(self, pool: ConnectionPool) -> None:
        self.pool = pool

    def create_admin(self, login: str, password_hash: str) -> Admin:
        normalized = login.strip().casefold()
        if not normalized:
            raise ValueError("login must not be empty")

        with self.pool.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO admins (login, password_hash)
                VALUES (%s, %s)
                RETURNING admin_id, login, password_hash, active
                """,
                (normalized, password_hash),
            ).fetchone()
            return Admin(*row)

    def by_login(self, login: str) -> Admin | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                """
                SELECT admin_id, login, password_hash, active
                FROM admins
                WHERE login = %s
                """,
                (login.strip().casefold(),),
            ).fetchone()
            return Admin(*row) if row is not None else None

    def open_session(
        self, admin_id: int, token_digest: bytes, expires_at: datetime
    ) -> None:
        with self.pool.connection() as conn:
            row = conn.execute(
                """
                INSERT INTO admin_sessions (admin_id, token_digest, expires_at)
                SELECT admin_id, %s, %s FROM admins
                WHERE admin_id = %s AND active
                RETURNING admin_id
                """,
                (token_digest, expires_at, admin_id),
            ).fetchone()
            if row is None:
                raise ValueError("administrator unavailable")

    def resolve_session(self, token_digest: bytes, now: datetime) -> Admin | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                """
                SELECT a.admin_id, a.login, a.password_hash, a.active
                FROM admin_sessions AS s
                JOIN admins AS a ON a.admin_id = s.admin_id
                WHERE s.token_digest = %s
                  AND s.revoked_at IS NULL
                  AND s.expires_at > %s
                  AND a.active
                """,
                (token_digest, now),
            ).fetchone()
            return Admin(*row) if row is not None else None

    def revoke_session(self, token_digest: bytes) -> None:
        with self.pool.connection() as conn:
            conn.execute(
                """
                UPDATE admin_sessions SET revoked_at = CURRENT_TIMESTAMP
                WHERE token_digest = %s AND revoked_at IS NULL
                """,
                (token_digest,),
            )
