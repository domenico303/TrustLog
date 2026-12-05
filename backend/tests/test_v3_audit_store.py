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


def test_audit_reader_handles_ranges_gaps_and_missing_events(audit_schema):
    from app.adapters.persistence.v3_audit_read import PostgresAuditRead

    conn, _ = audit_schema
    reader = PostgresAuditRead(conn)
    assert reader.local_ids(1, None) == ()

    for block_id in (1, 3):
        conn.execute(
            """
            INSERT INTO v2_blocks
                (block_id, source_id, submission_id, version, event_count,
                 closed_at, prev_hash, merkle_root, block_hash, signature)
            VALUES (%s, 'audit-reader', %s, 2, 1, clock_timestamp(),
                    %s, %s, %s, %s)
            """,
            (block_id, f"s{block_id}", bytes(32), b"m" * 32,
             bytes([block_id]) * 32, b"s" * 64),
        )

    assert reader.local_ids(1, 3) == (1, 3)
    assert reader.local_ids(1, 1) == (1,)
    assert reader.local_ids(2, 2) == ()
    assert reader.local_ids(2, None) == (3,)
    assert reader.load_optional(2) is None

    bundle = reader.load_optional(3)
    assert bundle is not None
    assert bundle.header.block_id == 3
    assert bundle.header.event_count == 1
    assert bundle.records == ()


def test_audit_keeps_snapshot_and_releases_lease_on_error(audit_schema):
    from app.adapters.persistence.v3_audit import PostgresAuditStore

    setup, schema = audit_schema
    with ConnectionPool(
        kwargs={"options": f"-c search_path={schema} -c statement_timeout=10000"},
        min_size=1, max_size=1, open=False, timeout=5,
    ) as pool:
        pool.open(wait=True, timeout=10)
        store = PostgresAuditStore(pool)
        failure = RuntimeError("verification interrupted")

        with pytest.raises(RuntimeError) as caught:
            with store.audit("ordinary") as reader:
                assert reader.local_ids(1, None) == ()

                # The fixture's independent connection commits this insert immediately.
                setup.execute(
                    """
                    INSERT INTO v2_blocks
                        (block_id, source_id, submission_id, version, event_count,
                         closed_at, prev_hash, merkle_root, block_hash, signature)
                    VALUES (1, 'audit-snapshot', 's1', 2, 1, clock_timestamp(),
                            %s, %s, %s, %s)
                    """,
                    (bytes(32), b"m" * 32, b"h" * 32, b"s" * 64),
                )
                assert reader.local_ids(1, None) == ()
                assert reader.load_optional(1) is None
                raise failure

        assert caught.value is failure
        assert setup.execute(
            "SELECT audit_lease_id, audit_mode, audit_expires_at "
            "FROM v2_chain_state WHERE singleton"
        ).fetchone() == (None, None, None)

        with store.audit("ordinary") as next_reader:
            assert next_reader.local_ids(1, None) == (1,)
            bundle = next_reader.load_optional(1)
            assert bundle is not None
            assert bundle.header.submission_id == "s1"
