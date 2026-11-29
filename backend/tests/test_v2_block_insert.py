from contextlib import nullcontext
from dataclasses import replace
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import uuid4

import psycopg
import pytest
from psycopg.errors import CheckViolation
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2_blocks import PostgresBlockStore
from app.domain.v2 import BlockBundle, BlockHeader, EncryptedEvent, GateClosed, ReceiptV2


def test_insert_rolls_back_second_event_failure_then_accepts_same_block():
    with psycopg.connect(autocommit=True) as conn:
        assert conn.execute("SELECT current_database()").fetchone() == ("trustlog_test",)

        with conn.transaction(force_rollback=True):
            # Isola lo stato del test e lo ripristina con il rollback finale.
            original_state = conn.execute(
                "SELECT last_block_id, acquisition_open FROM v2_chain_state "
                "WHERE singleton FOR UPDATE"
            ).fetchone()
            assert original_state is not None
            conn.execute("UPDATE v2_chain_state SET acquisition_open = TRUE WHERE singleton")

            pool = Mock(spec=ConnectionPool)
            pool.connection.return_value = nullcontext(conn)
            store = PostgresBlockStore(pool)
            source_id = "insert-test"
            submission_id = uuid4().hex
            now = datetime.now(timezone.utc)

            with store.acquisition() as tx:
                block_id, prev_hash = tx.reserve_next()
                header = BlockHeader(
                    version=2, block_id=block_id, source_id=source_id,
                    submission_id=submission_id, merkle_root=b"m" * 32,
                    event_count=2, closed_at=now, prev_hash=prev_hash,
                )
                first = EncryptedEvent(
                    source_id=source_id, submission_id=submission_id, position=0,
                    event_id="e1", timestamp=now, admin_id="ext-17",
                    action_type="login", metadata={}, nonce=b"a" * 12,
                    ciphertext=b"first", tag=b"t" * 16, digest=b"d" * 32,
                )
                second = replace(
                    first, position=1, event_id="e2", action_type="logout",
                    nonce=b"b" * 12, ciphertext=b"second",
                )
                valid = BlockBundle(
                    records=(first, second), header=header,
                    block_hash=b"h" * 32, signature=b"s" * 64,
                )
                invalid = replace(valid, records=(first, replace(second, tag=b"x" * 15)))

                with pytest.raises(CheckViolation) as failure:
                    tx.insert(invalid)
                assert failure.value.diag.table_name == "v2_events"

                counts = conn.execute(
                    """
                    SELECT (SELECT count(*) FROM v2_blocks WHERE block_id = %s),
                           (SELECT count(*) FROM v2_events WHERE block_id = %s),
                           (SELECT count(*) FROM v2_anchors WHERE block_id = %s)
                    """,
                    (block_id, block_id, block_id),
                ).fetchone()
                assert counts == (0, 0, 0)
                assert tx.find(source_id, submission_id) is None
                assert tx.reserve_next() == (block_id, prev_hash)

                receipt = tx.insert(valid)
                assert receipt == ReceiptV2(source_id, submission_id, 2, block_id, "pending")

            with store.acquisition() as tx:
                saved = tx.find(source_id, submission_id)
                assert saved is not None
                assert saved.bundle == valid
                assert saved.receipt == receipt
                with pytest.raises(GateClosed):
                    tx.reserve_next()

            assert conn.execute(
                "SELECT last_block_id, acquisition_open FROM v2_chain_state WHERE singleton"
            ).fetchone() == (block_id, False)

        assert conn.execute(
            "SELECT last_block_id, acquisition_open FROM v2_chain_state WHERE singleton"
        ).fetchone() == original_state
