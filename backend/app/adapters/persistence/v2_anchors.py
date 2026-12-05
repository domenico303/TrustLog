from datetime import datetime, timedelta
from uuid import uuid4

from psycopg_pool import ConnectionPool

from app.domain.v2 import AnchorJob, PreparedTx, StaleClaim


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
                # A competing claim stays non-blocking, as for the anchor row.
                state = conn.execute(
                    """
                    SELECT audit_lease_id IS NOT NULL AND audit_expires_at > clock_timestamp()
                    FROM v2_chain_state WHERE singleton FOR UPDATE SKIP LOCKED
                    """
                ).fetchone()
                if state is None or state[0]:
                    return None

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

    def save_prepared(self, job: AnchorJob, attempt: PreparedTx) -> None:
        with self.pool.connection() as conn:
            with conn.transaction():
                row = conn.execute(
                    """
                    SELECT chain_id, contract_address, tx_nonce, tx_hash, raw_tx
                    FROM v2_anchors
                    WHERE block_id = %s
                    FOR UPDATE
                    """,
                    (job.block_id,),
                ).fetchone()

                # Check the deadline after acquiring the row lock.
                active = conn.execute(
                    """
                    SELECT 1 FROM v2_anchors
                    WHERE block_id = %s AND status = 'pending'
                      AND lease_id = %s AND lease_expires_at > clock_timestamp()
                    """,
                    (job.block_id, job.lease_id),
                ).fetchone()
                if row is None or active is None:
                    raise StaleClaim(f"Inactive lease for block {job.block_id}")

                prepared = (
                    attempt.chain_id, attempt.contract, attempt.nonce,
                    attempt.tx_hash, attempt.raw_tx,
                )
                if row == prepared:
                    return
                if any(value is not None for value in row):
                    raise ValueError(
                        f"A different or incomplete transaction is stored for block {job.block_id}"
                    )

                conn.execute(
                    """
                    UPDATE v2_anchors
                    SET chain_id = %s, contract_address = %s, tx_nonce = %s,
                        tx_hash = %s, raw_tx = %s
                    WHERE block_id = %s
                    """,
                    (*prepared, job.block_id),
                )

    def mark_broadcast(self, job: AnchorJob, tx_hash: str) -> None:
        with self.pool.connection() as conn:
            with conn.transaction():
                # Lock first so the lease check also covers time spent waiting.
                conn.execute(
                    "SELECT block_id FROM v2_anchors WHERE block_id = %s FOR UPDATE",
                    (job.block_id,),
                )
                row = conn.execute(
                    """
                    SELECT tx_hash, raw_tx IS NOT NULL
                    FROM v2_anchors
                    WHERE block_id = %s AND status = 'pending'
                      AND lease_id = %s AND lease_expires_at > clock_timestamp()
                    """,
                    (job.block_id, job.lease_id),
                ).fetchone()
                if row is None:
                    raise StaleClaim(f"Inactive lease for block {job.block_id}")

                stored_hash, has_raw_tx = row
                if not has_raw_tx or stored_hash != tx_hash:
                    raise ValueError(
                        f"Broadcast does not match the prepared transaction for block {job.block_id}"
                    )

                conn.execute(
                    """
                    UPDATE v2_anchors
                    SET broadcast_at = clock_timestamp()
                    WHERE block_id = %s AND broadcast_at IS NULL
                    """,
                    (job.block_id,),
                )

    def confirm(self, job: AnchorJob, tx_hash: str) -> None:
        with self.pool.connection() as conn:
            with conn.transaction():
                # Use the same lock order as acquisition: chain state first.
                state = conn.execute(
                    "SELECT last_block_id FROM v2_chain_state "
                    "WHERE singleton FOR UPDATE"
                ).fetchone()
                if state is None:
                    raise RuntimeError("Missing V2 chain state")

                conn.execute(
                    "SELECT block_id FROM v2_anchors WHERE block_id = %s FOR UPDATE",
                    (job.block_id,),
                )
                row = conn.execute(
                    """
                    SELECT tx_hash, raw_tx IS NOT NULL
                    FROM v2_anchors
                    WHERE block_id = %s AND status = 'pending'
                      AND lease_id = %s AND lease_expires_at > clock_timestamp()
                    """,
                    (job.block_id, job.lease_id),
                ).fetchone()
                if row is None:
                    raise StaleClaim(f"Inactive lease for block {job.block_id}")

                stored_hash, has_raw_tx = row
                if not has_raw_tx or stored_hash != tx_hash:
                    raise ValueError(
                        f"Confirmation does not match the prepared transaction for block {job.block_id}"
                    )
                if state[0] != job.block_id:
                    raise ValueError(f"Block {job.block_id} is not the current chain head")

                conn.execute(
                    """
                    UPDATE v2_anchors
                    SET status = 'confirmed', confirmed_at = clock_timestamp(),
                        lease_id = NULL, lease_expires_at = NULL, last_error = NULL
                    WHERE block_id = %s
                    """,
                    (job.block_id,),
                )
                conn.execute(
                    """
                    UPDATE v2_chain_state
                    SET acquisition_open = NOT EXISTS (
                        SELECT 1 FROM v2_anchors WHERE status <> 'confirmed'
                    )
                    WHERE singleton
                    """
                )

    def retry_at(self, job: AnchorJob, when: datetime, reason: str) -> None:
        if when.utcoffset() is None:
            raise ValueError("Retry time must include a timezone")
        if not reason.strip():
            raise ValueError("Retry reason must not be empty")

        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    "SELECT block_id FROM v2_anchors WHERE block_id = %s FOR UPDATE",
                    (job.block_id,),
                )
                row = conn.execute(
                    """
                    UPDATE v2_anchors
                    SET attempts = attempts + 1,
                        status = CASE WHEN attempts + 1 >= 5
                                      THEN 'failed' ELSE 'pending' END,
                        next_attempt_at = %s,
                        last_error = %s,
                        lease_id = NULL,
                        lease_expires_at = NULL
                    WHERE block_id = %s AND status = 'pending'
                      AND lease_id = %s
                      AND lease_expires_at > clock_timestamp()
                    RETURNING attempts
                    """,
                    (when, reason, job.block_id, job.lease_id),
                ).fetchone()
                if row is None:
                    raise StaleClaim(f"Inactive lease for block {job.block_id}")

    def suspend(self, job: AnchorJob, reason: str) -> None:
        if not reason.strip():
            raise ValueError("Suspension reason must not be empty")

        with self.pool.connection() as conn:
            with conn.transaction():
                # Follow the lock order used by confirm: chain state, then anchor.
                state = conn.execute(
                    "SELECT singleton FROM v2_chain_state WHERE singleton FOR UPDATE"
                ).fetchone()
                if state is None:
                    raise RuntimeError("Missing V2 chain state")

                conn.execute(
                    "SELECT block_id FROM v2_anchors WHERE block_id = %s FOR UPDATE",
                    (job.block_id,),
                )
                suspended = conn.execute(
                    """
                    UPDATE v2_anchors
                    SET status = 'failed',
                        last_error = %s,
                        lease_id = NULL,
                        lease_expires_at = NULL
                    WHERE block_id = %s AND status = 'pending'
                      AND lease_id = %s
                      AND lease_expires_at > clock_timestamp()
                    RETURNING block_id
                    """,
                    (reason, job.block_id, job.lease_id),
                ).fetchone()
                if suspended is None:
                    raise StaleClaim(f"Inactive lease for block {job.block_id}")

                conn.execute(
                    "UPDATE v2_chain_state SET acquisition_open = FALSE WHERE singleton"
                )

    def request_recovery(self, block_id: int) -> bool:
        """Queue the same failed head for reconciliation by the worker."""
        from app.application.ports.v3 import CycleBusy

        with self.pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    """
                    SELECT last_block_id, acquisition_open,
                           audit_lease_id IS NOT NULL AND audit_expires_at > clock_timestamp()
                    FROM v2_chain_state WHERE singleton FOR UPDATE
                    """
                ).fetchone()
                if state is None:
                    raise RuntimeError("Missing V2 chain state")
                head, gate_open, auditing = state
                if auditing:
                    raise CycleBusy("Recovery blocked by active audit")
                if head != block_id or gate_open:
                    return False
                row = conn.execute(
                    """
                    UPDATE v2_anchors
                    SET status = 'pending', attempts = 0, next_attempt_at = clock_timestamp(),
                        lease_id = NULL, lease_expires_at = NULL
                    WHERE block_id = %s AND status = 'failed'
                      AND (lease_id IS NULL OR lease_expires_at <= clock_timestamp())
                    RETURNING block_id
                    """,
                    (block_id,),
                ).fetchone()
                return row is not None
