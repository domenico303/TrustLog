from datetime import datetime, timedelta, timezone
from secrets import token_bytes
from uuid import uuid4

from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2 import PostgresAdminStore


def test_admin_login_and_session_lifecycle():
    login = "v2-test-" + uuid4().hex
    digest = token_bytes(32)
    now = datetime.now(timezone.utc)
    expires = now + timedelta(minutes=10)

    with ConnectionPool(min_size=1, max_size=2, open=False) as pool:
        pool.open(wait=True, timeout=10)
        with pool.connection() as conn:
            assert conn.execute("SELECT current_database()").fetchone() == (
                "trustlog_test",
            ), "Il test richiede il database trustlog_test"

        store = PostgresAdminStore(pool)
        admin = store.create_admin("  " + login.upper() + "  ", "test-only-hash")
        try:
            assert admin.login == login
            assert admin.active
            assert store.by_login(login.upper()) == admin

            store.open_session(admin.admin_id, digest, expires)
            assert store.resolve_session(digest, now) == admin
            assert store.resolve_session(digest, expires) is None

            store.revoke_session(digest)
            assert store.resolve_session(digest, now) is None
        finally:
            with pool.connection() as conn:
                conn.execute(
                    "DELETE FROM admin_sessions WHERE admin_id = %s",
                    (admin.admin_id,),
                )
                conn.execute(
                    "DELETE FROM admins WHERE admin_id = %s",
                    (admin.admin_id,),
                )
