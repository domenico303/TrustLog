from unittest.mock import Mock

import pytest
from fastapi.testclient import TestClient

from app.adapters.api.v2_admin import SESSION_COOKIE
from app.application.use_cases.v3_consult_event import ConsultEvent
from v2_support import ADMIN_LOGIN, ADMIN_PASSWORD, make_harness
from test_v2_api import login


def test_private_consultation_requires_live_session():
    h = make_harness()
    blocks, evidence = Mock(), Mock()
    row = Mock(position=0)
    blocks.load.return_value.records = [row]
    consult = ConsultEvent(h.components.auth, blocks, evidence)
    with TestClient(h.app()) as client:
        with pytest.raises(PermissionError):
            consult.execute(None, 1, 0)
        blocks.load.assert_not_called()
        evidence.open_event.assert_not_called()
        assert login(client, ADMIN_LOGIN, ADMIN_PASSWORD).status_code == 303
        token = client.cookies.get(SESSION_COOKIE)
        assert consult.execute(token, 1, 0) == evidence.open_event.return_value
        evidence.open_event.assert_called_once_with(row)
        csrf = client.get("/api/v2/admin/session").json()["csrf_token"]
        assert client.post("/auth/logout", data={"csrf": csrf}, follow_redirects=False).status_code == 303
        assert client.get("/api/v2/admin/session").status_code == 401
        with pytest.raises(PermissionError):
            consult.execute(token, 1, 0)
        evidence.open_event.assert_called_once()


@pytest.mark.parametrize("signature", [b"", bytes(64)])
def test_bad_signature_stops_worker_before_publication(signature):
    from dataclasses import replace
    from test_v2_anchor_worker import seeded

    h = seeded()
    block = h.db.blocks.load(1)
    h.db.tamper(1, replace(block, signature=signature))
    assert h.worker.run_once() == "suspended"
    assert h.gateway.prepared == h.gateway.broadcasts == 0
