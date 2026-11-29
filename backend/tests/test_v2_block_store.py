from contextlib import nullcontext
from datetime import datetime, timezone
from unittest.mock import Mock
from uuid import uuid4

import psycopg
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v2_blocks import PostgresBlockStore
from app.domain.v2 import BlockBundle, BlockHeader, EncryptedEvent


def test_load_restores_block_and_events_in_position_order():
    with psycopg.connect(autocommit=True) as conn:
        assert conn.execute("SELECT current_database()").fetchone() == (
            "trustlog_test",
        ), "Il test richiede trustlog_test"

        with conn.transaction(force_rollback=True):
            block_id = conn.execute(
                "SELECT COALESCE(MAX(block_id), 0) + 1 FROM v2_blocks"
            ).fetchone()[0]
            submission_id = uuid4().hex
            now = datetime.now(timezone.utc)
            header = BlockHeader(
                version=2,
                block_id=block_id,
                source_id="pam-demo",
                submission_id=submission_id,
                merkle_root=b"m" * 32,
                event_count=2,
                closed_at=now,
                prev_hash=b"p" * 32,
            )
            block_hash = b"h" * 32
            signature = b"s" * 64

            conn.execute(
                """
                INSERT INTO v2_blocks
                    (version, block_id, source_id, submission_id, merkle_root,
                     event_count, closed_at, prev_hash, block_hash, signature)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (header.version, block_id, header.source_id, submission_id,
                 header.merkle_root, header.event_count, now, header.prev_hash,
                 block_hash, signature),
            )

            events = []
            for position, action in enumerate(("login", "logout")):
                marker = bytes([position + 1])
                events.append(EncryptedEvent(
                    source_id=header.source_id,
                    submission_id=submission_id,
                    position=position,
                    event_id=f"e{position + 1}",
                    timestamp=now,
                    admin_id="ext-17",
                    action_type=action,
                    metadata={"position": position},
                    nonce=marker * 12,
                    ciphertext=b"cipher" + marker,
                    tag=marker * 16,
                    digest=marker * 32,
                ))

            for event in reversed(events):
                conn.execute(
                    """
                    INSERT INTO v2_events
                        (block_id, position, event_id, event_timestamp, admin_id,
                         action_type, metadata, nonce, ciphertext, tag, digest)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (block_id, event.position, event.event_id, event.timestamp,
                     event.admin_id, event.action_type, Jsonb(event.metadata),
                     event.nonce, event.ciphertext, event.tag, event.digest),
                )

            # Use the open transaction so load can read the uncommitted fixture.
            pool = Mock(spec=ConnectionPool)
            pool.connection.return_value = nullcontext(conn)
            result = PostgresBlockStore(pool).load(block_id)

            assert result == BlockBundle(
                records=tuple(events),
                header=header,
                block_hash=block_hash,
                signature=signature,
            )

        assert conn.execute(
            "SELECT count(*) FROM v2_blocks WHERE source_id = %s AND submission_id = %s",
            (header.source_id, submission_id),
        ).fetchone() == (0,)
