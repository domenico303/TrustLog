"""PostgreSQL read queries for the V3 administrator dashboard."""

from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool


def recent_confirmed_blocks(pool: ConnectionPool, limit: int = 20) -> list[dict]:
    """Return the most recently confirmed blocks across all sources."""
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    with pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT b.block_id,
                       b.submission_id,
                       b.source_id,
                       b.event_count,
                       a.status AS anchor_status,
                       a.confirmed_at,
                       NULL::text AS reason
                FROM v2_blocks AS b
                JOIN v2_anchors AS a ON a.block_id = b.block_id
                WHERE a.status = 'confirmed'
                ORDER BY a.confirmed_at DESC NULLS LAST, b.block_id DESC
                LIMIT %s
                """,
                (limit,),
            )
            return cursor.fetchall()


def unconfirmed_blocks(pool: ConnectionPool, limit: int = 20) -> list[dict]:
    """Return failed anchors first, followed by pending anchors."""
    if not 1 <= limit <= 100:
        raise ValueError("limit must be between 1 and 100")

    with pool.connection() as conn:
        with conn.cursor(row_factory=dict_row) as cursor:
            cursor.execute(
                """
                SELECT b.block_id,
                       b.submission_id,
                       b.source_id,
                       b.event_count,
                       a.status AS anchor_status,
                       a.confirmed_at,
                       a.last_error AS reason,
                       a.attempts,
                       a.next_attempt_at AS next_retry_at
                FROM v2_blocks AS b
                JOIN v2_anchors AS a ON a.block_id = b.block_id
                WHERE a.status IN ('failed', 'pending')
                ORDER BY CASE WHEN a.status = 'failed' THEN 0 ELSE 1 END,
                         b.block_id DESC
                LIMIT %s
                """,
                (limit,),
            )
            return cursor.fetchall()
