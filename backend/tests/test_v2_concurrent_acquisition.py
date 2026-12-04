from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone
from pathlib import Path
from queue import Queue
from time import monotonic, sleep
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2_blocks import PostgresBlockStore
from app.domain.v2 import BlockBundle, BlockHeader, EncryptedEvent


def test_concurrent_retransmission_reads_first_committed_submission():
    schema = "acquisition_test_" + uuid4().hex
    migration = Path(__file__).resolve().parents[2] / "database/migrations/002_v2.sql"
    source_id = "pam-demo"
    submission_id = "concurrent-001"
    now = datetime.now(timezone.utc)

    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            setup.execute(migration.read_text(encoding="utf-8-sig"))
            setup.execute(migration.with_name("003_audit.sql").read_text(encoding="utf-8-sig"))

            options = f"-c search_path={schema} -c statement_timeout=15000"
            with ConnectionPool(
                kwargs={"options": options}, min_size=1, max_size=1, open=False
            ) as first_pool, ConnectionPool(
                kwargs={"options": options}, min_size=1, max_size=1, open=False
            ) as second_pool:
                first_pool.open(wait=True, timeout=10)
                second_pool.open(wait=True, timeout=10)
                first = PostgresBlockStore(first_pool)
                second = PostgresBlockStore(second_pool)
                worker_pid = Queue()

                def retransmit():
                    with second_pool.connection() as conn:
                        worker_pid.put(conn.info.backend_pid)
                    with second.acquisition() as tx:
                        return tx.find(source_id, submission_id)

                with first_pool.connection() as conn:
                    first_pid = conn.info.backend_pid

                with ThreadPoolExecutor(max_workers=1) as executor:
                    with first.acquisition() as tx:
                        assert tx.find(source_id, submission_id) is None
                        block_id, prev_hash = tx.reserve_next()
                        record = EncryptedEvent(
                            source_id, submission_id, 0, "e1", now, "ext-17",
                            "login", {}, b"n" * 12, b"cipher", b"t" * 16, b"d" * 32,
                        )
                        header = BlockHeader(
                            2, block_id, source_id, submission_id, b"m" * 32,
                            1, now, prev_hash,
                        )
                        bundle = BlockBundle((record,), header, b"h" * 32, b"s" * 64)
                        receipt = tx.insert(bundle)

                        # The first transaction is still open after insert.
                        future = executor.submit(retransmit)
                        second_pid = worker_pid.get(timeout=5)
                        deadline = monotonic() + 5
                        while monotonic() < deadline:
                            blockers = setup.execute(
                                "SELECT pg_blocking_pids(%s)", (second_pid,)
                            ).fetchone()[0]
                            if first_pid in blockers:
                                break
                            sleep(0.02)
                        else:
                            raise AssertionError("Second acquisition never waited on the first")

                    # The first transaction has committed and released its lock.
                    existing = future.result(timeout=10)

                assert existing is not None
                assert existing.receipt == receipt
                assert existing.bundle == bundle
                counts = setup.execute(
                    """
                    SELECT (SELECT count(*) FROM v2_blocks),
                           (SELECT count(*) FROM v2_events),
                           (SELECT count(*) FROM v2_anchors)
                    """
                ).fetchone()
                assert counts == (1, 1, 1)
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
