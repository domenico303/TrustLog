from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2_anchors import PostgresAnchorStore
from app.domain.v2 import PreparedTx, StaleClaim


@pytest.mark.parametrize("operation", ["retry", "suspend"])
def test_anchor_failure_handling(operation):
    migration = Path(__file__).resolve().parents[2] / "database/migrations/002_v2.sql"
    schema = "retry_test_" + uuid4().hex
    prepared = PreparedTx(
        chain_id=11155111,
        contract="0x" + "12" * 20,
        nonce=7,
        tx_hash="0x" + "ab" * 32,
        raw_tx=b"signed-test-transaction",
    )

    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            now = datetime.now(timezone.utc)
            with setup.transaction():
                setup.execute(migration.read_text(encoding="utf-8-sig"))
                setup.execute(migration.with_name("003_audit.sql").read_text(encoding="utf-8-sig"))
                setup.execute(
                    """
                    INSERT INTO v2_blocks
                        (block_id, source_id, submission_id, version, event_count,
                         closed_at, prev_hash, merkle_root, block_hash, signature)
                    VALUES (1, 'retry-test', 's1', 2, 1, %s, %s, %s, %s, %s)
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
                min_size=1, max_size=2, open=False,
            ) as pool:
                pool.open(wait=True, timeout=10)
                store = PostgresAnchorStore(pool)
                job = store.claim_due(now)
                assert job is not None and job.attempts == 0
                store.save_prepared(job, prepared)

                if operation == "suspend":
                    # Force lease expiry using the PostgreSQL clock.
                    setup.execute(
                        "UPDATE v2_anchors SET lease_expires_at = "
                        "clock_timestamp() - interval '1 second' WHERE block_id = 1"
                    )
                    with pytest.raises(StaleClaim):
                        store.suspend(job, "expired worker")

                    assert setup.execute(
                        "SELECT status, last_error FROM v2_anchors WHERE block_id = 1"
                    ).fetchone() == ("pending", None)

                    current = store.claim_due(datetime.now(timezone.utc))
                    assert current is not None and current.prepared == prepared
                    assert current.lease_id != job.lease_id

                    reason = "on-chain hash mismatch"
                    store.suspend(current, reason)

                    row = setup.execute(
                        """
                        SELECT status, last_error, attempts, lease_id,
                               lease_expires_at, tx_hash, raw_tx
                        FROM v2_anchors WHERE block_id = 1
                        """
                    ).fetchone()
                    assert row == (
                        "failed", reason, 0, None, None,
                        prepared.tx_hash, prepared.raw_tx,
                    )
                    assert setup.execute(
                        "SELECT acquisition_open FROM v2_chain_state WHERE singleton"
                    ).fetchone() == (False,)
                    assert store.claim_due(now + timedelta(days=1)) is None
                    return

                for attempt in range(1, 6):
                    due = now + timedelta(seconds=30)
                    reason = f"rpc timeout {attempt}"
                    store.retry_at(job, due, reason)

                    # Una seconda segnalazione con lo stesso lease deve fallire.
                    with pytest.raises(StaleClaim):
                        store.retry_at(job, due, reason)

                    row = setup.execute(
                        """
                        SELECT status, attempts, next_attempt_at, last_error,
                               lease_id, lease_expires_at, tx_hash, raw_tx
                        FROM v2_anchors WHERE block_id = 1
                        """
                    ).fetchone()
                    expected_status = "failed" if attempt == 5 else "pending"
                    assert row == (
                        expected_status, attempt, due, reason, None, None,
                        prepared.tx_hash, prepared.raw_tx,
                    )
                    assert store.claim_due(due - timedelta(microseconds=1)) is None

                    job = store.claim_due(due)
                    if attempt < 5:
                        assert job is not None
                        assert job.attempts == attempt
                        assert job.prepared == prepared
                    else:
                        assert job is None
                        assert store.claim_due(due + timedelta(days=1)) is None
                    now = due

                assert setup.execute(
                    "SELECT acquisition_open FROM v2_chain_state WHERE singleton"
                ).fetchone() == (False,)
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
