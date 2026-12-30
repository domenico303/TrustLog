"""Regression tests for the active adapter and the administration boundary."""
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pytest
from fastapi.testclient import TestClient

from app.adapters.cryptography.v2 import KeyStoreAdapter
from app.application.use_cases.manage_system import ManageSystemUseCase
from app.domain.evidence import BlockEvidence
from app.domain.v2 import Admin
from app.infrastructure.bootstrap import Container, build_evidence_service
from app.main import create_app

ADMIN = Admin(1, "operator", "unused", True)


def test_default_factory_uses_key_store_adapter(tmp_path, monkeypatch):
    for name in ("AES_KEY", "SIGNING_SEED", "TRUSTED_PUBLIC_KEY"):
        path = tmp_path / name
        path.write_bytes(bytes(32))
        monkeypatch.setenv(f"TRUSTLOG_{name}_FILE", str(path))
    evidence = build_evidence_service()
    assert type(evidence) is BlockEvidence
    assert isinstance(evidence._keys, KeyStoreAdapter)
    record = evidence._keys.encrypt(b"event", associated_data=b"meta")
    assert evidence._keys.decrypt(record, associated_data=b"meta") == b"event"


@pytest.mark.parametrize("actor", [None, replace(ADMIN, active=False)])
def test_queries_authorize_before_delegation(actor):
    events, reports = Mock(), Mock()
    service = ManageSystemUseCase(Mock(), None, Mock(), events=events, reports=reports)
    for method, args in ((service.list_events, ()), (service.list_blocks, ()),
                         (service.list_reports, ()), (service.get_report, ("saved",))):
        with pytest.raises(PermissionError):
            method(actor, *args)
    assert not events.mock_calls and not reports.mock_calls


def test_management_delegates_filters_and_pagination():
    events, reports = Mock(), Mock()
    service = ManageSystemUseCase(Mock(), None, Mock(), events=events, reports=reports)
    selection = dict(source_id="source", submission_id="submission", block_id=7, offset=2, limit=3)
    assert service.list_events(ADMIN, **selection) is events.execute.return_value
    events.execute.assert_called_once_with(ADMIN, **selection)
    blocks = dict(anchor_status="confirmed", source_id="source", first=3, last=8, offset=1, limit=2)
    assert service.list_blocks(ADMIN, **blocks) is reports.list_blocks.return_value
    reports.list_blocks.assert_called_once_with(ADMIN, **blocks)
    service.list_reports(ADMIN, block_id=7, offset=4, limit=5)
    reports.list_reports.assert_called_once_with(ADMIN, block_id=7, offset=4, limit=5)
    service.get_report(ADMIN, "saved")
    reports.get_report.assert_called_once_with(ADMIN, "saved")


def test_console_queries_use_one_management_instance():
    auth = Mock()
    auth.resolve.side_effect = lambda token: ADMIN if token == "demo" else None
    v2 = SimpleNamespace(auth=auth, worker_loop=None, worker=None, audit=Mock(),
                         cookies=SimpleNamespace(secure=False))
    v3 = SimpleNamespace(events=Mock(), reports=Mock())
    container = Container(None, lambda: None, v2, Mock(), v3)
    app = create_app(container_factory=lambda: container)
    with TestClient(app) as client:
        service = app.state.management
        assert app.state.v3_reports.service is service
        for path, method in (("events", "list_events"), ("blocks", "list_blocks"),
                             ("reports", "list_reports"), ("reports/saved", "get_report")):
            url = "/api/v3/admin/" + path
            with patch.object(service, method, return_value={"ok": True}) as call:
                client.cookies.clear()
                assert client.get(url).status_code == 401
                call.assert_not_called()
                client.cookies.set("trustlog_session", "demo")
                assert client.get(url).json() == {"ok": True}
                assert call.call_args.args[0] == ADMIN
        assert client.get("/api/v3/admin/events?limit=101").status_code == 422
        assert client.get("/api/v3/admin/blocks?first=3&last=1").status_code == 422
        auth.resolve.side_effect = lambda token: replace(ADMIN, active=False)
        assert client.get("/api/v3/admin/events").status_code == 403
