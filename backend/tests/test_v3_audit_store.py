from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Barrier
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v3_audit import release_audit, reserve_audit
from app.application.ports.v3 import CycleBusy


@pytest.fixture
def audit_schema():
    migrations = Path(__file__).resolve().parents[2] / "database/migrations"
    schema = "audit_test_" + uuid4().hex

    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            with setup.transaction():
                for name in ("002_v2.sql", "003_audit.sql"):
                    setup.execute((migrations / name).read_text(encoding="utf-8-sig"))
            yield setup, schema
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


def test_two_connections_cannot_reserve_the_same_audit(audit_schema):
    setup, schema = audit_schema
    ready = Barrier(2, timeout=10)
    options = f"-c search_path={schema} -c statement_timeout=10000"

    def compete():
        with ConnectionPool(
            kwargs={"options": options}, min_size=1, max_size=1, open=False
        ) as pool:
            pool.open(wait=True, timeout=10)
            with pool.connection() as conn:
                pid = conn.execute("SELECT pg_backend_pid()").fetchone()[0]

            ready.wait()
            try:
                token = reserve_audit(pool, "ordinary")
            except CycleBusy:
                return pid, None
            return pid, token

    with ThreadPoolExecutor(max_workers=2) as executor:
        futures = [executor.submit(compete) for _ in range(2)]
        results = [future.result(timeout=30) for future in futures]

    assert len({pid for pid, _ in results}) == 2
    winners = [token for _, token in results if token is not None]
    assert len(winners) == 1

    state = setup.execute(
        """
        SELECT audit_lease_id, audit_mode,
               audit_expires_at > clock_timestamp(), acquisition_open
        FROM v2_chain_state WHERE singleton
        """
    ).fetchone()
    assert state == (winners[0], "ordinary", True, True)


def test_expired_owner_cannot_release_new_audit(audit_schema):
    setup, schema = audit_schema
    with ConnectionPool(
        kwargs={"options": f"-c search_path={schema}"},
        min_size=1, max_size=1, open=False,
    ) as pool:
        pool.open(wait=True, timeout=10)
        first = reserve_audit(pool, "ordinary")
        setup.execute(
            "UPDATE v2_chain_state "
            "SET audit_expires_at = clock_timestamp() - interval '1 second' "
            "WHERE singleton"
        )
        assert release_audit(pool, first) is False

        second = reserve_audit(pool, "ordinary")
        assert second != first
        assert release_audit(pool, first) is False

        state_query = """
            SELECT audit_lease_id, audit_mode, audit_expires_at > clock_timestamp()
            FROM v2_chain_state WHERE singleton
        """
        assert setup.execute(state_query).fetchone() == (second, "ordinary", True)
        assert release_audit(pool, second) is True
        assert setup.execute(state_query).fetchone() == (None, None, None)
