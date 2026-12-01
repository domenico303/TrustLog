from psycopg import Error
from psycopg.errors import UniqueViolation
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool, PoolTimeout

from app.application.ports.audit_log_repository import (
    DuplicateSubmission,
    PersistenceError,
)
from app.domain.submission import Receipt, Submission


class PostgresAuditLogRepository:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def save(self, submission: Submission) -> Receipt:
        try:
            with self.pool.connection() as conn:
                with conn.transaction():
                    conn.execute(
                        """
                        INSERT INTO submissions (source_id, submission_id)
                        VALUES (%s, %s)
                        """,
                        (submission.source_id, submission.submission_id),
                    )

                    for position, event in enumerate(submission.events):
                        conn.execute(
                            """
                            INSERT INTO events (
                                source_id, submission_id, position, event_id,
                                timestamp, payload, metadata
                            )
                            VALUES (%s, %s, %s, %s, %s, %s, %s)
                            """,
                            (
                                submission.source_id,
                                submission.submission_id,
                                position,
                                event.event_id,
                                event.timestamp,
                                Jsonb(event.payload),
                                Jsonb(event.metadata),
                            ),
                        )
        except UniqueViolation as exc:
            if exc.diag.constraint_name == "submissions_pkey":
                raise DuplicateSubmission(submission.source_id, submission.submission_id) from exc
            raise PersistenceError() from exc
        except (Error, PoolTimeout) as exc:
            raise PersistenceError() from exc

        return Receipt(
            source_id=submission.source_id,
            submission_id=submission.submission_id,
            event_count=len(submission.events),
        )