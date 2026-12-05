from psycopg import Connection

from app.adapters.persistence.v2_blocks import _load_optional_bundle
from app.domain.v2 import BlockBundle


class PostgresAuditRead:
    def __init__(self, conn: Connection, check_owner=None):
        self.conn = conn
        self.check_owner = check_owner

    def local_ids(self, first: int, last: int | None) -> tuple[int, ...]:
        if self.check_owner is not None:
            self.check_owner()
        query = "SELECT block_id FROM v2_blocks WHERE block_id >= %s"
        params = (first,)
        if last is not None:
            query += " AND block_id <= %s"
            params = (first, last)
        rows = self.conn.execute(query + " ORDER BY block_id", params).fetchall()
        return tuple(row[0] for row in rows)

    def load_optional(self, block_id: int) -> BlockBundle | None:
        if self.check_owner is not None:
            self.check_owner()
        return _load_optional_bundle(self.conn, block_id)
