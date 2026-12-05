"""PostgreSQL coordination for V3 integrity audits."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from threading import Event, Thread
from uuid import UUID, uuid4

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v3_audit_read import PostgresAuditRead
from app.application.ports.v3 import CycleBusy, Mode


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


def renew_audit(conn, lease_id: UUID, duration: timedelta) -> bool:
    if duration <= timedelta(0):
        raise ValueError("Audit lease duration must be positive")
    with conn.transaction():
        result = conn.execute(
            """
            UPDATE v2_chain_state SET audit_expires_at = clock_timestamp() + %s
            WHERE singleton AND audit_lease_id = %s AND audit_expires_at > clock_timestamp()
            """,
            (duration, lease_id),
        )
        return result.rowcount == 1


class PostgresAuditStore:
    def __init__(self, pool: ConnectionPool, lease_duration: timedelta = timedelta(minutes=2)):
        self.pool = pool
        self.lease_duration = lease_duration

    @contextmanager
    def audit(self, mode: Mode) -> Iterator[PostgresAuditRead]:
        duration = self.lease_duration
        token = reserve_audit(self.pool, mode, duration)
        stopped = Event()
        lost = Event()
        errors = []

        def heartbeat(conn):
            try:
                while not stopped.wait(duration.total_seconds() / 3):
                    if not renew_audit(conn, token, duration):
                        lost.set()
                        return
            except Exception as exc:
                errors.append(exc)
                lost.set()

        def check_owner():
            if lost.is_set():
                raise CycleBusy("Audit lease renewal failed") from next(iter(errors), None)

        try:
            with self.pool.connection() as reader:
                # The renewal connection commits independently of the read snapshot.
                # Clone the active connection parameters (including its search_path).
                params = reader.info.get_parameters()
                if reader.info.password:
                    params["password"] = reader.info.password
                params["connect_timeout"] = 5
                with psycopg.connect(**params, autocommit=True) as writer:
                    writer.execute("SET statement_timeout = '5s'")
                    if not renew_audit(writer, token, duration):
                        raise CycleBusy("Audit lease expired before snapshot")
                    thread = Thread(target=heartbeat, args=(writer,), daemon=True)
                    thread.start()
                    try:
                        with reader.transaction():
                            reader.execute(
                                "SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY"
                            )
                            yield PostgresAuditRead(reader, check_owner)
                            check_owner()
                    finally:
                        stopped.set()
                        thread.join()
                    check_owner()
        finally:
            released = release_audit(self.pool, token)
        if not released:
            raise CycleBusy("Audit lease expired before completion")


def build_audit_store(pool: ConnectionPool) -> PostgresAuditStore:
    return PostgresAuditStore(pool)


def list_blocks(pool, *, source_id, first, last, offset, limit) -> list[dict]:
    if offset < 0 or not 1 <= limit <= 100:
        raise ValueError("Invalid pagination")
    with pool.connection() as conn, conn.cursor(row_factory=dict_row) as cursor:
        cursor.execute(
            """
            SELECT b.block_id, b.source_id, b.submission_id, b.event_count, a.status AS anchor_status
            FROM v2_blocks b LEFT JOIN v2_anchors a ON a.block_id = b.block_id
            WHERE (%s::text IS NULL OR b.source_id = %s)
              AND (%s::bigint IS NULL OR b.block_id >= %s)
              AND (%s::bigint IS NULL OR b.block_id <= %s)
            ORDER BY b.block_id LIMIT %s OFFSET %s
            """,
            (source_id, source_id, first, first, last, last, limit, offset),
        )
        return cursor.fetchall()
