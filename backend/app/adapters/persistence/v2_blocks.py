from collections.abc import Iterator
from contextlib import contextmanager

from app.domain.v2 import GateClosed, ReceiptV2, StoredSubmission

from psycopg import Connection
from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool

from app.domain.v2 import BlockBundle, BlockHeader, EncryptedEvent


def _load_bundle(conn: Connection, block_id: int) -> BlockBundle:
    bundle = _load_optional_bundle(conn, block_id)
    if bundle is None:
        raise KeyError(f"Block {block_id} does not exist")
    return bundle


def _load_optional_bundle(conn: Connection, block_id: int) -> BlockBundle | None:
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
        return None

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

    @contextmanager
    def acquisition(self) -> Iterator["PostgresAcquisitionTx"]:
        with self.pool.connection() as conn:
            with conn.transaction():
                state = conn.execute(
                    """
                    SELECT singleton
                    FROM v2_chain_state
                    WHERE singleton = TRUE
                    FOR UPDATE
                    """
                ).fetchone()
                if state is None:
                    raise RuntimeError("Missing V2 chain state")
                yield PostgresAcquisitionTx(conn)


class PostgresAcquisitionTx:
    def __init__(self, conn: Connection) -> None:
        self.conn = conn

    def find(self, source_id: str, submission_id: str) -> StoredSubmission | None:
        row = self.conn.execute(
            """
            SELECT b.block_id, a.status
            FROM v2_blocks AS b
            LEFT JOIN v2_anchors AS a ON a.block_id = b.block_id
            WHERE b.source_id = %s AND b.submission_id = %s
            """,
            (source_id, submission_id),
        ).fetchone()
        if row is None:
            return None

        block_id, status = row
        if status is None:
            raise RuntimeError(f"Missing anchor state for block {block_id}")

        bundle = _load_bundle(self.conn, block_id)
        receipt = ReceiptV2(
            source_id=source_id,
            submission_id=submission_id,
            event_count=bundle.header.event_count,
            block_id=block_id,
            anchor_status=status,
        )
        return StoredSubmission(bundle=bundle, receipt=receipt)

    def reserve_next(self) -> tuple[int, bytes]:
        row = self.conn.execute(
            """
            SELECT s.acquisition_open
                   AND (s.audit_lease_id IS NULL OR s.audit_expires_at <= clock_timestamp())
                       AS acquisition_allowed,
                   s.last_block_id, b.block_hash
            FROM v2_chain_state AS s
            LEFT JOIN v2_blocks AS b ON b.block_id = s.last_block_id
            WHERE s.singleton = TRUE
            """
        ).fetchone()
        if row is None:
            raise RuntimeError("Missing V2 chain state")

        acquisition_allowed, last_block_id, previous_hash = row
        if not acquisition_allowed:
            raise GateClosed("New submissions are suspended")
        if last_block_id is None:
            return 1, bytes(32)
        if previous_hash is None:
            raise RuntimeError(f"Missing predecessor hash for block {last_block_id}")
        return last_block_id + 1, previous_hash

    def insert(self, bundle: BlockBundle) -> ReceiptV2:
        header = bundle.header
        records = bundle.records

        expected_id, expected_prev_hash = self.reserve_next()
        if header.block_id != expected_id or header.prev_hash != expected_prev_hash:
            raise ValueError("Block ID or predecessor does not match chain state")
        if not records or header.event_count != len(records):
            raise ValueError("Invalid event count")

        for position, record in enumerate(records):
            if record.position != position:
                raise ValueError("Event positions must be consecutive from zero")
            if (record.source_id, record.submission_id) != (
                header.source_id, header.submission_id
            ):
                raise ValueError("Event belongs to a different submission")

        with self.conn.transaction():
            self.conn.execute(
                """
                INSERT INTO v2_blocks
                    (block_id, source_id, submission_id, version, event_count,
                     closed_at, prev_hash, merkle_root, block_hash, signature)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                """,
                (header.block_id, header.source_id, header.submission_id,
                 header.version, header.event_count, header.closed_at,
                 header.prev_hash, header.merkle_root, bundle.block_hash,
                 bundle.signature),
            )

            with self.conn.cursor() as cursor:
                cursor.executemany(
                    """
                    INSERT INTO v2_events
                        (block_id, position, event_id, event_timestamp, admin_id,
                         action_type, metadata, nonce, ciphertext, tag, digest)
                    VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
                    """,
                    (
                        (header.block_id, record.position, record.event_id,
                         record.timestamp, record.admin_id, record.action_type,
                         Jsonb(record.metadata), record.nonce, record.ciphertext,
                         record.tag, record.digest)
                        for record in records
                    ),
                )

            self.conn.execute(
                "INSERT INTO v2_anchors (block_id, status) VALUES (%s, 'pending')",
                (header.block_id,),
            )
            self.conn.execute(
                """
                UPDATE v2_chain_state
                SET last_block_id = %s, acquisition_open = FALSE
                WHERE singleton = TRUE
                """,
                (header.block_id,),
            )

        return ReceiptV2(
            source_id=header.source_id,
            submission_id=header.submission_id,
            event_count=header.event_count,
            block_id=header.block_id,
            anchor_status="pending",
        )
