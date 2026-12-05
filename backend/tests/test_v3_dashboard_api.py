from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.adapters.api.v3_dashboard import build_dashboard_router
from tests.test_v2_api import login
from tests.v2_support import make_harness


@pytest.fixture
def dashboard():
    summary = {
        "acquisition_open": True,
        "updated_at": "2026-12-04T17:04:15+00:00",
        "recent_blocks": [
            {
                "block_id": 1,
                "submission_id": "v2-001",
                "source_id": "pam-demo",
                "event_count": 2,
                "anchor_status": "confirmed",
                "confirmed_at": "2026-12-01T10:00:00+00:00",
                "reason": None,
            }
        ],
        "incidents": [],
    }
    read_summary = Mock(return_value=summary)
    app = make_harness().app()
    app.include_router(build_dashboard_router(read_summary))
    with TestClient(app, base_url="http://testserver") as client:
        yield client, read_summary, summary


def test_anonymous_request_does_not_read_dashboard(dashboard):
    client, read_summary, _ = dashboard

    response = client.get("/api/v3/admin/dashboard", follow_redirects=False)

    assert response.status_code == 401
    read_summary.assert_not_called()


def test_authenticated_admin_receives_dashboard(dashboard):
    client, read_summary, expected = dashboard
    assert login(client).status_code == 303

    response = client.get("/api/v3/admin/dashboard", follow_redirects=False)

    assert response.status_code == 200
    assert response.json() == expected
    read_summary.assert_called_once_with()
