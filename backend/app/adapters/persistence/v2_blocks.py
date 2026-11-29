from psycopg import Connection
from psycopg_pool import ConnectionPool

from app.domain.v2 import BlockBundle, BlockHeader, EncryptedEvent


def _load_bundle(conn: Connection, block_id: int) -> BlockBundle:
    rows = conn.execute(
        """
        SELECT b.version, b.block_id, b.source_id, b.submission_id,
               b.merkle_root, b.event_count, b.closed_at, b.prev_hash,
               b.block_hash, b.signature,
               e.position, e.event_id, e.event_timestamp, e.admin_id,
               e.action_type, e.metadata, e.nonce, e.ciphertext, e.tag, e.digest
        FROM v2_blocks AS b
        LEFT JOIN v2_events AS e ON e.block_id = b.block_id
        WHERE b.block_id = %s
        ORDER BY e.position
        """,
        (block_id,),
    ).fetchall()

    if not rows:
        raise KeyError(f"Block {block_id} does not exist")

    first = rows[0]
    header = BlockHeader(
        version=first[0],
        block_id=first[1],
        source_id=first[2],
        submission_id=first[3],
        merkle_root=first[4],
        event_count=first[5],
        closed_at=first[6],
        prev_hash=first[7],
    )

    records = tuple(
        EncryptedEvent(
            source_id=header.source_id,
            submission_id=header.submission_id,
            position=row[10],
            event_id=row[11],
            timestamp=row[12],
            admin_id=row[13],
            action_type=row[14],
            metadata=row[15],
            nonce=row[16],
            ciphertext=row[17],
            tag=row[18],
            digest=row[19],
        )
        for row in rows
        if row[10] is not None
    )

    return BlockBundle(
        records=records,
        header=header,
        block_hash=first[8],
        signature=first[9],
    )


class PostgresBlockStore:
    def __init__(self, pool: ConnectionPool) -> None:
        self.pool = pool

    def load(self, block_id: int) -> BlockBundle:
        with self.pool.connection() as conn:
            return _load_bundle(conn, block_id)
