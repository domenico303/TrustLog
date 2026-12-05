from datetime import datetime

from psycopg.types.json import Jsonb
from psycopg_pool import ConnectionPool


def _report_block_ids(report: dict) -> list[int]:
    coverage = report["coverage"]
    candidates = []
    for field in ("expected_ids", "examined_ids", "missing_ids", "unchecked_ids"):
        candidates.extend(coverage.get(field, []))

    for item in report.get("selection", []):
        candidates.append(item["block_id"])

    for finding in report.get("findings", []):
        block_id = finding.get("block_id")
        if block_id is not None:
            candidates.append(block_id)

    for block_id in candidates:
        if type(block_id) is not int or block_id < 1:
            raise ValueError("Report block IDs must be positive integers")

    return sorted(set(candidates))


class PostgresReportStore:
    def __init__(self, pool: ConnectionPool):
        self.pool = pool

    def save(self, report: dict) -> None:
        report_id = report["report_id"]
        if not isinstance(report_id, str) or not report_id.strip():
            raise ValueError("report_id must be a non-empty string")

        checked_at = datetime.fromisoformat(report["checked_at"])
        if checked_at.utcoffset() is None:
            raise ValueError("checked_at must include a time zone")

        block_ids = _report_block_ids(report)
        with self.pool.connection() as conn:
            with conn.transaction():
                conn.execute(
                    """
                    INSERT INTO v3_reports (report_id, checked_at, document)
                    VALUES (%s, %s, %s)
                    """,
                    (report_id, checked_at, Jsonb(report)),
                )
                if block_ids:
                    conn.execute(
                        """
                        INSERT INTO v3_report_blocks (report_id, block_id)
                        SELECT %s, block_id
                        FROM unnest(%s::bigint[]) AS ids(block_id)
                        """,
                        (report_id, block_ids),
                    )

    def get(self, report_id: str) -> dict | None:
        with self.pool.connection() as conn:
            row = conn.execute(
                "SELECT document FROM v3_reports WHERE report_id = %s",
                (report_id,),
            ).fetchone()
        return row[0] if row is not None else None

    def recent(
        self, *, block_id: int | None, offset: int, limit: int
    ) -> tuple[list[dict], int]:
        if offset < 0 or not 1 <= limit <= 100:
            raise ValueError("Expected offset >= 0 and limit between 1 and 100")

        with self.pool.connection() as conn:
            rows = conn.execute(
                """
                WITH matching AS (
                    SELECT r.report_id, r.checked_at
                    FROM v3_reports AS r
                    WHERE %s::bigint IS NULL OR EXISTS (
                        SELECT 1
                        FROM v3_report_blocks AS b
                        WHERE b.report_id = r.report_id AND b.block_id = %s
                    )
                ),
                page AS (
                    SELECT report_id, checked_at
                    FROM matching
                    ORDER BY checked_at DESC, report_id ASC
                    LIMIT %s OFFSET %s
                )
                SELECT totals.total, r.document
                FROM (SELECT count(*) AS total FROM matching) AS totals
                LEFT JOIN page AS p ON TRUE
                LEFT JOIN v3_reports AS r ON r.report_id = p.report_id
                ORDER BY p.checked_at DESC, p.report_id ASC
                """,
                (block_id, block_id, limit, offset),
            ).fetchall()

        total = rows[0][0]
        documents = [document for _, document in rows if document is not None]
        return documents, total
