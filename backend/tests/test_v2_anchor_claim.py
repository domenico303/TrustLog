from contextlib import nullcontext
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest

from app.domain.v2 import PreparedTx, StaleClaim
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2_anchors import PostgresAnchorStore


def test_prepared_transaction_survives_takeover():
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
                setup.execute(migration.with_name("003_audit.sql").read_text(encoding="utf-8-sig"))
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
                prepared = PreparedTx(
                    chain_id=11155111,
                    contract="0x" + "12" * 20,
                    nonce=7,
                    tx_hash="0x" + "ab" * 32,
                    raw_tx=b"signed-test-transaction",
                )
                # Use a fresh connection for the first lease holder.
                writer = PostgresAnchorStore(pool)
                writer.save_prepared(first_job, prepared)
                writer.save_prepared(first_job, prepared)

                different = PreparedTx(
                    chain_id=prepared.chain_id,
                    contract=prepared.contract,
                    nonce=8,
                    tx_hash="0x" + "cd" * 32,
                    raw_tx=b"different-test-transaction",
                )
                with pytest.raises(ValueError):
                    writer.save_prepared(first_job, different)

                recovered = second_worker.claim_due(now + timedelta(seconds=60))
                assert recovered is not None
                assert recovered.block_id == first_job.block_id
                assert recovered.block_hash == first_job.block_hash
                assert recovered.lease_id != first_job.lease_id
                assert recovered.attempts == 0
                assert recovered.prepared == prepared

                # Even an identical retry must be refused with the old lease.
                with pytest.raises(StaleClaim):
                    writer.save_prepared(first_job, prepared)

                writer.save_prepared(recovered, prepared)

                def broadcast_state():
                    return setup.execute(
                        "SELECT status, tx_hash, broadcast_at FROM v2_anchors "
                        "WHERE block_id = %s",
                        (recovered.block_id,),
                    ).fetchone()

                # Un hash diverso da quello preparato deve lasciare la riga intatta.
                before = broadcast_state()
                assert before == ("pending", prepared.tx_hash, None)
                with pytest.raises(ValueError):
                    writer.mark_broadcast(recovered, different.tx_hash)
                assert broadcast_state() == before

                # Il primo broadcast registra l'istante e conserva lo stato pending.
                writer.mark_broadcast(recovered, prepared.tx_hash)
                first_broadcast = broadcast_state()
                assert first_broadcast[:2] == ("pending", prepared.tx_hash)
                assert first_broadcast[2] is not None

                # Una notifica ripetuta deve conservare il primo timestamp.
                writer.mark_broadcast(recovered, prepared.tx_hash)
                assert broadcast_state() == first_broadcast

                # Stesso lease_id, ma scadenza gia' trascorsa sul clock di PostgreSQL.
                setup.execute(
                    "UPDATE v2_anchors "
                    "SET lease_expires_at = clock_timestamp() - interval '1 second' "
                    "WHERE block_id = %s",
                    (recovered.block_id,),
                )
                with pytest.raises(StaleClaim):
                    writer.mark_broadcast(recovered, prepared.tx_hash)
                assert broadcast_state() == first_broadcast



                # Riproduce lo stato lasciato da insert: blocco in testa e gate chiuso.
                setup.execute(
                    "UPDATE v2_chain_state SET last_block_id = %s, "
                    "acquisition_open = FALSE WHERE singleton",
                    (recovered.block_id,),
                )

                def confirmation_state():
                    return setup.execute(
                        """
                        SELECT a.status, a.confirmed_at, a.lease_id,
                               a.lease_expires_at, s.acquisition_open
                        FROM v2_anchors AS a
                        JOIN v2_chain_state AS s ON s.last_block_id = a.block_id
                        WHERE s.singleton AND a.block_id = %s
                        """,
                        (recovered.block_id,),
                    ).fetchone()

                before = confirmation_state()
                assert before[0] == "pending" and before[1] is None
                assert before[4] is False
                with pytest.raises(StaleClaim):
                    writer.confirm(recovered, prepared.tx_hash)
                assert confirmation_state() == before

                current = writer.claim_due(datetime.now(timezone.utc))
                assert current is not None
                assert current.prepared == prepared
                before = confirmation_state()
                with pytest.raises(ValueError):
                    writer.confirm(current, different.tx_hash)
                assert confirmation_state() == before

                writer.confirm(current, prepared.tx_hash)
                status, confirmed_at, lease_id, expires_at, gate = confirmation_state()
                assert status == "confirmed"
                assert confirmed_at is not None
                assert lease_id is None and expires_at is None
                assert gate is True
                assert writer.claim_due(datetime.now(timezone.utc)) is None

        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
