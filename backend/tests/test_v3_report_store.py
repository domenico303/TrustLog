import json
from pathlib import Path
from uuid import uuid4

import psycopg
import pytest
from psycopg import sql
from psycopg.errors import CheckViolation
from psycopg_pool import ConnectionPool

from app.adapters.persistence.v3_reports import PostgresReportStore


@pytest.fixture
def report_db():
    repo = Path(__file__).resolve().parents[2]
    migration = repo / "database/migrations/004_reports.sql"
    schema = "report_test_" + uuid4().hex

    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            with setup.transaction():
                setup.execute(migration.read_text(encoding="utf-8-sig"))
            with ConnectionPool(
                kwargs={"options": f"-c search_path={schema}"},
                min_size=1, max_size=1, open=False,
            ) as pool:
                pool.open(wait=True, timeout=10)
                yield setup, PostgresReportStore(pool)
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))


@pytest.fixture
def offline_report():
    backend = Path(__file__).resolve().parents[1]
    fixture = backend / "app/static/v3/shared/fixtures.json"
    return json.loads(fixture.read_text(encoding="utf-8-sig"))["inconclusive"]


def test_save_preserves_offline_report_and_indexes_block_once(report_db, offline_report):
    conn, store = report_db
    store.save(offline_report)

    saved = conn.execute(
        "SELECT document FROM v3_reports WHERE report_id = %s",
        (offline_report["report_id"],),
    ).fetchone()
    assert saved == (offline_report,)
    assert conn.execute(
        "SELECT report_id, block_id FROM v3_report_blocks"
    ).fetchall() == [(offline_report["report_id"], 1)]


def test_save_rolls_back_document_on_block_index_failure(report_db, offline_report):
    conn, store = report_db
    offline_report["coverage"]["missing_ids"] = [2]
    conn.execute(
        "ALTER TABLE v3_report_blocks ADD CONSTRAINT reject_block_two "
        "CHECK (block_id <> 2)"
    )

    with pytest.raises(CheckViolation) as failure:
        store.save(offline_report)

    assert failure.value.diag.constraint_name == "reject_block_two"
    assert conn.execute("SELECT count(*) FROM v3_reports").fetchone() == (0,)
    assert conn.execute("SELECT count(*) FROM v3_report_blocks").fetchone() == (0,)


def test_get_returns_saved_document_or_none(report_db, offline_report):
    _, store = report_db
    assert store.get("unknown-report") is None
    store.save(offline_report)
    assert store.get(offline_report["report_id"]) == offline_report


def test_recent_orders_pages_and_finds_missing_block(report_db, offline_report):
    from copy import deepcopy

    _, store = report_db
    assert store.recent(block_id=None, offset=0, limit=10) == ([], 0)

    def save_report(report_id, checked_at, missing_ids):
        document = deepcopy(offline_report)
        document["report_id"] = report_id
        document["checked_at"] = checked_at
        document["coverage"]["missing_ids"] = missing_ids
        store.save(document)
        return document

    # Insert tied reports in reverse order to exercise the report_id tie-breaker.
    tied_b = save_report("report-b", "2026-12-01T10:00:00Z", [])
    tied_a = save_report("report-a", "2026-12-01T10:00:00Z", [2])
    newest = save_report("report-c", "2026-12-01T11:00:00Z", [])

    assert store.recent(block_id=None, offset=0, limit=2) == ([newest, tied_a], 3)
    assert store.recent(block_id=None, offset=2, limit=2) == ([tied_b], 3)

    # Block 2 occurs only in missing_ids. No local block row is needed.
    assert store.recent(block_id=2, offset=0, limit=10) == ([tied_a], 1)
    assert store.recent(block_id=2, offset=1, limit=10) == ([], 1)
    assert store.recent(block_id=99, offset=0, limit=10) == ([], 0)
