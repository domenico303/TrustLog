from __future__ import annotations

from fastapi import Request
from fastapi.testclient import TestClient
import pytest

from app.adapters.api.v3_reports import (
    InMemoryReportStore,
    ReportConsultationService,
    ReportNotFoundError,
    UnauthorizedAdminError,
    create_reports_test_app,
)
from app.domain.v2 import Admin

DEMO_TX_HASH = "0x918fed492a08dea51408a2b0e6a25782fec20a02c40795aee4252126d5506d8f"
DEMO_CONTRACT = "0x320b9aF38c66a9c10C103d11Df464964150cBe15"

ACTIVE_ADMIN = Admin(admin_id=1, login="demo-admin", password_hash="h", active=True)
INACTIVE_ADMIN = Admin(admin_id=2, login="disabled-admin", password_hash="h", active=False)


def _sample_blocks() -> list[dict]:
    return [
        {
            "block_id": 1,
            "source_id": "pam-demo",
            "submission_id": "v2-001",
            "event_count": 2,
            "anchor_status": "confirmed",
            "confirmed_at": "2026-12-01T10:00:00Z",
            "tx_hash": DEMO_TX_HASH,
            "chain_id": 11155111,
        },
        {
            "block_id": 2,
            "source_id": "pam-demo",
            "submission_id": "v3-002",
            "event_count": 3,
            "anchor_status": "confirmed",
            "confirmed_at": "2026-12-02T11:30:00Z",
            "tx_hash": "0x" + "ab" * 32,
            "chain_id": 11155111,
        },
        {
            "block_id": 3,
            "source_id": "pam-demo",
            "submission_id": "v3-003",
            "event_count": 1,
            "anchor_status": "pending",
            "confirmed_at": None,
            "tx_hash": None,
            "chain_id": 11155111,
        },
    ]


def _sample_reports() -> list[dict]:
    return [
        {
            "report_id": "rep-001",
            "scope": "full",
            "mode": "ordinary",
            "range": {"first": 1, "last": 1},
            "source_id": "pam-demo",
            "admin_id": 1,
            "checked_at": "2026-12-01T10:05:00Z",
            "selection": [{"block_id": 1, "position": 0}],
            "levels": {"L1": "passed", "L2": "passed", "L3": "inconclusive"},
            "coverage": {
                "expected_ids": [],
                "examined_ids": [1],
                "missing_ids": [],
                "unchecked_ids": [1],
            },
            "chain_view": None,
            "findings": [
                {
                    "level": 3,
                    "verdict": "inconclusive",
                    "code": "rpc_unavailable",
                    "block_id": 1,
                    "position": None,
                }
            ],
        },
        {
            "report_id": "rep-002",
            "scope": "full",
            "mode": "ordinary",
            "range": {"first": 1, "last": 3},
            "source_id": "pam-demo",
            "admin_id": 1,
            "checked_at": "2026-12-02T12:00:00Z",
            "selection": [{"block_id": 1, "position": 0}],
            "levels": {"L1": "passed", "L2": "passed", "L3": "anomalous"},
            "coverage": {
                "expected_ids": [1, 2, 3],
                "examined_ids": [1, 2],
                "missing_ids": [3],
                "unchecked_ids": [],
            },
            "chain_view": {
                "chain_id": 11155111,
                "contract": DEMO_CONTRACT,
                "height": 12264004,
                "block_ref": "0x" + "cd" * 32,
                "last_id": 3,
            },
            "findings": [
                {
                    "level": 3,
                    "verdict": "anomalous",
                    "code": "missing_local_block",
                    "block_id": 3,
                    "position": None,
                }
            ],
        },
        {
            "report_id": "rep-003",
            "scope": "local",
            "mode": "ordinary",
            "range": {"first": 1, "last": 1},
            "source_id": "pam-demo",
            "admin_id": 1,
            "checked_at": "2026-12-02T12:00:00Z",  # tie-breaker: rep-003 > rep-002
            "selection": [{"block_id": 1, "position": 0}],
            "levels": {"L1": "passed", "L2": "passed", "L3": "not_requested"},
            "coverage": {
                "expected_ids": [],
                "examined_ids": [1],
                "missing_ids": [],
                "unchecked_ids": [],
            },
            "chain_view": None,
            "findings": [],
        },
    ]


def _make_block_lister(blocks: list[dict]):
    def list_blocks(*, source_id=None, first=None, last=None, offset=0, limit=100):
        rows = list(blocks)
        if source_id is not None:
            rows = [b for b in rows if b["source_id"] == source_id]
        if first is not None:
            rows = [b for b in rows if b["block_id"] >= first]
        if last is not None:
            rows = [b for b in rows if b["block_id"] <= last]
        rows.sort(key=lambda b: b["block_id"])
        return rows[offset : offset + limit]

    return list_blocks


def _make_client(
    store: InMemoryReportStore,
    blocks: list[dict],
    *,
    session_admin: Admin | None = ACTIVE_ADMIN,
) -> TestClient:
    def resolve(request: Request) -> Admin | None:
        if request.headers.get("x-test-auth") == "anon":
            return None
        if request.headers.get("x-test-auth") == "disabled":
            return INACTIVE_ADMIN
        return session_admin

    app = create_reports_test_app(store, _make_block_lister(blocks), resolve_admin=resolve)
    return TestClient(app)


def test_confirmed_blocks_include_unaudited_block_and_explorer_links() -> None:
    store = InMemoryReportStore([_sample_reports()[0]])  # only block 1 audited
    client = _make_client(store, _sample_blocks())

    res = client.get("/api/v3/admin/blocks?anchor_status=confirmed")
    assert res.status_code == 200
    body = res.json()
    assert body["total"] == 2
    assert [b["block_id"] for b in body["items"]] == [1, 2]

    # Block 1 has an audit and Etherscan link; Block 2 is confirmed without any audit yet.
    assert body["items"][0]["last_audit"]["report_id"] == "rep-001"
    assert body["items"][0]["explorer_url"] == f"https://sepolia.etherscan.io/tx/{DEMO_TX_HASH}"
    assert body["items"][1]["last_audit"] is None


def test_reports_pagination_sorting_missing_block_filter_and_direct_lookup() -> None:
    store = InMemoryReportStore(_sample_reports())
    client = _make_client(store, _sample_blocks())

    # Sorted by checked_at DESC, report_id DESC tie-breaker: rep-003, rep-002, rep-001
    page1 = client.get("/api/v3/admin/reports?offset=0&limit=2")
    assert page1.status_code == 200
    body1 = page1.json()
    assert body1["total"] == 3
    assert [r["report_id"] for r in body1["items"]] == ["rep-003", "rep-002"]

    page2 = client.get("/api/v3/admin/reports?offset=2&limit=2")
    assert page2.status_code == 200
    assert [r["report_id"] for r in page2.json()["items"]] == ["rep-001"]

    # Filtering by missing block ID 3 still finds rep-002 (present in missing_ids/findings)
    missing_filter = client.get("/api/v3/admin/reports?block_id=3")
    assert missing_filter.status_code == 200
    assert [r["report_id"] for r in missing_filter.json()["items"]] == ["rep-002"]

    # Direct lookup by ID returns persisted report (same after refresh / backend restart)
    detail = client.get("/api/v3/admin/reports/rep-002")
    assert detail.status_code == 200
    doc = detail.json()
    assert doc["report_id"] == "rep-002"
    assert doc["levels"]["L3"] == "anomalous"
    assert doc["coverage"]["missing_ids"] == [3]
    assert doc["chain_view"]["explorer_url"] == f"https://sepolia.etherscan.io/address/{DEMO_CONTRACT}"

    # Restarted app reading from the same persistent store returns identical report
    client_after_restart = _make_client(store, _sample_blocks())
    detail_after_restart = client_after_restart.get("/api/v3/admin/reports/rep-002")
    assert detail_after_restart.status_code == 200
    assert detail_after_restart.json() == doc

    # Unknown report_id returns 404
    unknown = client.get("/api/v3/admin/reports/does-not-exist")
    assert unknown.status_code == 404
    assert unknown.json()["error"] == "report_not_found"


def test_partial_report_and_empty_archive() -> None:
    empty_client = _make_client(InMemoryReportStore(), [])
    res_reports = empty_client.get("/api/v3/admin/reports")
    assert res_reports.status_code == 200
    assert res_reports.json()["items"] == []
    assert res_reports.json()["total"] == 0

    res_blocks = empty_client.get("/api/v3/admin/blocks?anchor_status=confirmed")
    assert res_blocks.status_code == 200
    assert res_blocks.json()["items"] == []

    # Partial report preserves inconclusive verdict, reasons and coverage without RPC calls
    partial_client = _make_client(InMemoryReportStore([_sample_reports()[0]]), _sample_blocks())
    partial = partial_client.get("/api/v3/admin/reports/rep-001").json()
    assert partial["levels"] == {"L1": "passed", "L2": "passed", "L3": "inconclusive"}
    assert partial["findings"][0]["code"] == "rpc_unavailable"
    assert partial["coverage"]["unchecked_ids"] == [1]


def test_authorization_enforced_in_routes_and_directly_in_service() -> None:
    store = InMemoryReportStore(_sample_reports())
    client = _make_client(store, _sample_blocks())

    assert client.get("/api/v3/admin/reports", headers={"x-test-auth": "anon"}).status_code == 401
    assert client.get("/api/v3/admin/reports/rep-001", headers={"x-test-auth": "anon"}).status_code == 401
    assert client.get("/api/v3/admin/blocks", headers={"x-test-auth": "anon"}).status_code == 401

    assert client.get("/api/v3/admin/reports", headers={"x-test-auth": "disabled"}).status_code == 403
    assert client.get("/api/v3/admin/reports/rep-001", headers={"x-test-auth": "disabled"}).status_code == 403

    # Direct use-case call outside HTTP routes also enforces active administrator check
    service = ReportConsultationService(store, _make_block_lister(_sample_blocks()))
    with pytest.raises(UnauthorizedAdminError):
        service.list_reports(None)
    with pytest.raises(UnauthorizedAdminError):
        service.get_report(INACTIVE_ADMIN, "rep-001")
    with pytest.raises(ReportNotFoundError):
        service.get_report(ACTIVE_ADMIN, "missing-id")
