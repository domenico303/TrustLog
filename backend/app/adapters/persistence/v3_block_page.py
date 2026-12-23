"""Paginated block summaries for the administrative report archive."""
from psycopg import sql
from psycopg.rows import dict_row


def block_page(pool, *, anchor_status, source_id, first, last, offset, limit):
    conditions = []
    values = []
    for predicate, value in (
        ("a.status = %s", anchor_status), ("b.source_id = %s", source_id),
        ("b.block_id >= %s", first), ("b.block_id <= %s", last),
    ):
        if value is not None:
            conditions.append(sql.SQL(predicate))
            values.append(value)
    relation = sql.SQL(" FROM v2_blocks b LEFT JOIN v2_anchors a USING (block_id)")
    if conditions:
        relation += sql.SQL(" WHERE ") + sql.SQL(" AND ").join(conditions)
    with pool.connection() as conn, conn.transaction():
        conn.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ, READ ONLY")
        total = conn.execute(sql.SQL("SELECT count(*)") + relation, values).fetchone()[0]
        with conn.cursor(row_factory=dict_row) as cur:
            cur.execute(sql.SQL("""
                SELECT b.block_id, b.source_id, b.submission_id, b.event_count,
                       b.closed_at,
                       '0x' || encode(b.merkle_root, 'hex') AS merkle_root,
                       '0x' || encode(b.block_hash, 'hex') AS block_hash,
                       a.status AS anchor_status, a.confirmed_at, a.tx_hash,
                       a.chain_id, a.contract_address,
                       a.attempts, a.last_error AS reason, a.next_attempt_at AS next_retry_at
            """) + relation + sql.SQL(" ORDER BY b.block_id LIMIT %s OFFSET %s"),
                [*values, limit, offset])
            return cur.fetchall(), total
