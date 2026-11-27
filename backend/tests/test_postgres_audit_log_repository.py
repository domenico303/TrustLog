from datetime import datetime, timezone
from uuid import uuid4

import pytest
from psycopg import sql
from psycopg_pool import ConnectionPool

from app.adapters.persistence.postgres_audit_log_repository import (
    PostgresAuditLogRepository,
)
from app.application.ports.audit_log_repository import PersistenceError
from app.domain.submission import Event, Submission


def counts(conn):
    return conn.execute(
        """
        SELECT (SELECT count(*) FROM submissions),
               (SELECT count(*) FROM events)
        """
    ).fetchone()


def test_second_event_failure_rolls_back_entire_submission():
    source_id = "rollback-test"
    submission_id = uuid4().hex
    constraint_name = "reject_second_" + submission_id
    constraint = sql.Identifier(constraint_name)
    timestamp = datetime.now(timezone.utc)

    submission = Submission(
        source_id=source_id,
        submission_id=submission_id,
        events=[
            Event(event_id="e1", timestamp=timestamp, payload={}, metadata={}),
            Event(event_id="e2", timestamp=timestamp, payload={}, metadata={}),
        ],
    )

    with ConnectionPool(min_size=1, max_size=2) as pool:
        with pool.connection() as conn:
            assert conn.execute("SELECT current_database()").fetchone() == (
                "trustlog_test",
            )
            before = counts(conn)
            conn.execute(
                sql.SQL(
                    "ALTER TABLE events ADD CONSTRAINT {} "
                    "CHECK (source_id <> {} OR submission_id <> {} OR position <> 1)"
                ).format(
                    constraint,
                    sql.Literal(source_id),
                    sql.Literal(submission_id),
                )
            )

        try:
            with pytest.raises(PersistenceError) as failure:
                PostgresAuditLogRepository(pool).save(submission)

            # Conferma che il fallimento sia proprio quello sul secondo evento.
            assert failure.value.__cause__.diag.constraint_name == constraint_name

            with pool.connection() as conn:
                assert counts(conn) == before
                for table in ("submissions", "events"):
                    query = sql.SQL(
                        "SELECT count(*) FROM {} "
                        "WHERE source_id = %s AND submission_id = %s"
                    ).format(sql.Identifier(table))
                    assert conn.execute(
                        query, (source_id, submission_id)
                    ).fetchone() == (0,)
        finally:
            with pool.connection() as conn:
                conn.execute(
                    sql.SQL("ALTER TABLE events DROP CONSTRAINT {}").format(
                        constraint
                    )
                )