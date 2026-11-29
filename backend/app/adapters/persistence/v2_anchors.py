from datetime import datetime, timedelta
from uuid import uuid4

from psycopg_pool import ConnectionPool

from app.domain.v2 import AnchorJob, PreparedTx


LEASE_DURATION = timedelta(seconds=60)


class PostgresAnchorStore:
    def __init__(self, pool: ConnectionPool) -> None:
        self.pool = pool

    def claim_due(self, now: datetime) -> AnchorJob | None:
        if now.utcoffset() is None:
            raise ValueError("now must include a timezone")

        lease_id = uuid4().hex
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    WITH candidate AS (
                        SELECT block_id
                        FROM v2_anchors
                        WHERE status = 'pending'
                          AND next_attempt_at <= %s
                          AND (lease_expires_at IS NULL OR lease_expires_at <= %s)
                        ORDER BY next_attempt_at, block_id
                        LIMIT 1
                        FOR UPDATE SKIP LOCKED
                    )
                    UPDATE v2_anchors AS a
                    SET lease_id = %s, lease_expires_at = %s
                    FROM candidate AS c, v2_blocks AS b
                    WHERE a.block_id = c.block_id AND b.block_id = a.block_id
                    RETURNING a.block_id, b.block_hash, a.attempts,
                              a.chain_id, a.contract_address, a.tx_nonce,
                              a.tx_hash, a.raw_tx
                    """,
                    (now, now, lease_id, now + LEASE_DURATION),
                ).fetchone()

                if row is None:
                    return None

                block_id, block_hash, attempts, chain_id, contract, nonce, tx_hash, raw_tx = row
                fields = (chain_id, contract, nonce, tx_hash, raw_tx)
                prepared = None
                if any(value is not None for value in fields):
                    if any(value is None for value in fields):
                        raise ValueError(f"Incomplete prepared transaction for block {block_id}")
                    prepared = PreparedTx(chain_id, contract, nonce, tx_hash, raw_tx)

                return AnchorJob(block_id, block_hash, attempts, prepared, lease_id)
