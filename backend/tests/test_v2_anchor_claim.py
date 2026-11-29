from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import psycopg
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2_anchors import PostgresAnchorStore


def test_claim_is_exclusive_until_lease_expires():
    migration = Path(__file__).resolve().parents[2] / "database/migrations/002_v2.sql"
    schema = "claim_test_" + uuid4().hex
    now = datetime.now(timezone.utc)
    block_hash = b"h" * 32

    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            with setup.transaction():
                setup.execute(migration.read_text(encoding="utf-8-sig"))
                setup.execute(
                    """
                    INSERT INTO v2_blocks
                        (block_id, source_id, submission_id, version, event_count,
                         closed_at, prev_hash, merkle_root, block_hash, signature)
                    VALUES (1, 'claim-test', 's1', 2, 1, %s, %s, %s, %s, %s)
                    """,
                    (now, bytes(32), b"m" * 32, block_hash, b"s" * 64),
                )
                setup.execute(
                    "INSERT INTO v2_anchors (block_id, next_attempt_at) VALUES (1, %s)",
                    (now,),
                )

            # Un timeout rende visibile un eventuale blocco del secondo worker.
            options = f"-c search_path={schema} -c statement_timeout=5000"
            with ConnectionPool(
                kwargs={"options": options}, min_size=2, max_size=2, open=False
            ) as pool:
                pool.open(wait=True, timeout=10)
                second_worker = PostgresAnchorStore(pool)

                with pool.connection() as first_connection:
                    first_pool = Mock(spec=ConnectionPool)
                    first_pool.connection.return_value = nullcontext(first_connection)
                    first_worker = PostgresAnchorStore(first_pool)

                    with first_connection.transaction():
                        first_job = first_worker.claim_due(now)
                        assert first_job is not None
                        assert first_job.block_id == 1
                        assert first_job.block_hash == block_hash
                        assert first_job.attempts == 0
                        assert first_job.prepared is None

                        # La seconda connessione deve saltare la riga ancora bloccata.
                        assert second_worker.claim_due(now) is None

                # Dopo il commit la riga e' libera, ma il lease e' ancora valido.
                assert second_worker.claim_due(now + timedelta(seconds=59)) is None

                # Alla scadenza esatta lo stesso blocco torna disponibile.
                recovered = second_worker.claim_due(now + timedelta(seconds=60))
                assert recovered is not None
                assert recovered.block_id == first_job.block_id
                assert recovered.block_hash == first_job.block_hash
                assert recovered.lease_id != first_job.lease_id
                assert recovered.attempts == 0
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
