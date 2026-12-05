"""PostgreSQL coordination for V3 integrity audits."""

from datetime import timedelta
from uuid import UUID, uuid4

from psycopg_pool import ConnectionPool

from app.application.ports.v3 import CycleBusy, Mode


from contextlib import contextmanager
from collections.abc import Iterator
from app.adapters.persistence.v3_audit_read import PostgresAuditRead


def reserve_audit(
    pool: ConnectionPool,
    mode: Mode,
    lease_duration: timedelta = timedelta(minutes=2),
) -> UUID:
    """Reserve an audit cycle and return its owner token after commit."""
    if mode not in ("ordinary", "diagnostic"):
        raise ValueError("Invalid audit mode")
    if lease_duration <= timedelta(0):
        raise ValueError("Audit lease duration must be positive")

    lease_id = uuid4()
    with pool.connection() as conn:
        with conn.transaction():
            state = conn.execute(
                """
                SELECT acquisition_open
                FROM v2_chain_state
                WHERE singleton
                FOR UPDATE
                """
            ).fetchone()
            if state is None:
                raise RuntimeError("Missing V2 chain state")

            pending, failed = conn.execute(
                """
                SELECT EXISTS (SELECT 1 FROM v2_anchors WHERE status = 'pending'),
                       EXISTS (SELECT 1 FROM v2_anchors WHERE status = 'failed')
                """
            ).fetchone()

            if mode == "ordinary" and (not state[0] or pending or failed):
                raise CycleBusy("Ordinary audit unavailable during acquisition suspension")
            if mode == "diagnostic" and (pending or not failed):
                raise CycleBusy("Diagnostic audit requires a failed anchor and no pending work")

            reserved = conn.execute(
                """
                UPDATE v2_chain_state
                SET audit_lease_id = %s,
                    audit_mode = %s,
                    audit_expires_at = clock_timestamp() + %s
                WHERE singleton
                  AND (audit_lease_id IS NULL OR audit_expires_at <= clock_timestamp())
                RETURNING audit_lease_id
                """,
                (lease_id, mode, lease_duration),
            ).fetchone()
            if reserved is None:
                raise CycleBusy("Another audit owns the active lease")

    return lease_id



def release_audit(pool, lease_id) -> bool:
    """Release the active audit lease if it still belongs to the caller."""
    with pool.connection() as conn:
        result = conn.execute(
            """
            UPDATE v2_chain_state
               SET audit_lease_id = NULL,
                   audit_mode = NULL,
                   audit_expires_at = NULL
             WHERE singleton = TRUE
               AND audit_lease_id = %s
               AND audit_expires_at > clock_timestamp()
            """,
            (lease_id,),
        )
        return result.rowcount == 1


class PostgresAuditStore:
    def __init__(self, pool):
        self.pool = pool

    @contextmanager
    def audit(self, mode: Mode) -> Iterator[PostgresAuditRead]:
        lease_id = reserve_audit(self.pool, mode)
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    conn.execute(
                        "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                    )
                    yield PostgresAuditRead(conn)
        finally:
            released = release_audit(self.pool, lease_id)

        if not released:
            raise CycleBusy("Audit lease expired before completion")
