from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2_anchors import PostgresAnchorStore
from app.adapters.persistence.v3_dashboard_store import (
    recent_confirmed_blocks,
    unconfirmed_blocks,
)


def test_dashboard_distinguishes_retry_from_final_failure():
    migration = Path(__file__).resolve().parents[2] / "database/migrations/002_v2.sql"
    schema = "dashboard_test_" + uuid4().hex
    now = datetime.now(timezone.utc)

    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            with setup.transaction():
                setup.execute(migration.read_text(encoding="utf-8-sig"))
                setup.execute(migration.with_name("003_audit.sql").read_text(encoding="utf-8-sig"))
                setup.execute(
                    """
                    INSERT INTO v2_blocks
                        (block_id, source_id, submission_id, version, event_count,
                         closed_at, prev_hash, merkle_root, block_hash, signature)
                    VALUES (1, 'pam-test', 'retry-001', 2, 1, %s, %s, %s, %s, %s)
                    """,
                    (now, bytes(32), b"m" * 32, b"h" * 32, b"s" * 64),
                )
                setup.execute(
                    "UPDATE v2_chain_state SET last_block_id = 1, acquisition_open = FALSE"
                )
                setup.execute(
                    "INSERT INTO v2_anchors (block_id, next_attempt_at) VALUES (1, %s)",
                    (now,),
                )

            with ConnectionPool(
                kwargs={"options": f"-c search_path={schema}"},
                min_size=1, max_size=1, open=False,
            ) as pool:
                pool.open(wait=True, timeout=10)
                worker = PostgresAnchorStore(pool)

                for attempt in range(1, 6):
                    job = worker.claim_due(now)
                    assert job is not None
                    due = now + timedelta(seconds=30)
                    reason = f"RPC timeout {attempt}"
                    worker.retry_at(job, due, reason)

                    rows = unconfirmed_blocks(pool)
                    assert len(rows) == 1
                    row = rows[0]
                    assert row["block_id"] == 1
                    assert row["source_id"] == "pam-test"
                    assert row["submission_id"] == "retry-001"
                    assert row["event_count"] == 1
                    assert row["confirmed_at"] is None
                    assert row["attempts"] == attempt
                    assert row["reason"] == reason

                    if attempt < 5:
                        assert row["anchor_status"] == "pending"
                        assert row["next_retry_at"] == due
                    else:
                        assert row["anchor_status"] == "failed"
                        assert worker.claim_due(due + timedelta(days=1)) is None

                    assert recent_confirmed_blocks(pool) == []
                    now = due
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
