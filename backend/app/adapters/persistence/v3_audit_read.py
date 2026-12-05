from psycopg import Connection

from app.adapters.persistence.v2_blocks import _load_optional_bundle
from app.domain.v2 import BlockBundle


class PostgresAuditRead:
    def __init__(self, conn: Connection):
        self.conn = conn

    def local_ids(self, first: int, last: int | None) -> tuple[int, ...]:
        query = "SELECT block_id FROM v2_blocks WHERE block_id >= %s"
        params = (first,)
        if last is not None:
            query += " AND block_id <= %s"
            params = (first, last)
        rows = self.conn.execute(query + " ORDER BY block_id", params).fetchall()
        return tuple(row[0] for row in rows)

    def load_optional(self, block_id: int) -> BlockBundle | None:
        return _load_optional_bundle(self.conn, block_id)
