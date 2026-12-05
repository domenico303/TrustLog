"""Test audit-log V3: caso d'uso diretto e API, con store, digest, lettore e report simulati.

Casi richiesti dalla guida V3 (p. 7): audit sano, cancellazione in coda, RPC interrotto
a metà, predecessore mancante, doppio audit, accesso anonimo, sessione scaduta, CSRF
errato e recupero autorizzato; più selezione vuota, 409 di coordinamento, L3
inconclusivo, errore di scrittura del rapporto e report_id per la navigazione.

Da backend/:  python -m pytest -q tests/test_v3_admin_audit.py tests/test_v2_api.py
"""

from __future__ import annotations

import re
from dataclasses import replace
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.adapters.api.v2_admin import SESSION_COOKIE, csrf_for
from app.application.ports.v3 import CycleBusy
from app.application.use_cases.v3_audit import (
    AuditForbidden,
    AuditRequest,
    AuditRequestInvalid,
    AuditUnauthorized,
    EventRef,
    ReportNotSaved,
)
from tests.v2_support import ADMIN_LOGIN, ADMIN_PASSWORD, fixture_body
from tests.v3_support import later, make_v3_harness


def req(*refs, first=1, last=None, scope="local", mode="ordinary") -> AuditRequest:
    return AuditRequest(tuple(EventRef(b, p) for b, p in refs), first, last, scope, mode)


def levels(doc) -> dict[str, str]:
    return dict(doc["levels"])  # formato del kit: {"L1": esito, ...}


def codes(doc, level=None) -> set[tuple]:
    """Finding con livello numerico del kit (1, 2, 3) mostrato come "L1".."L3"."""
    return {(f"L{f['level']}", f["verdict"], f["code"], f["block_id"], f["position"])
            for f in doc["findings"] if level in (None, f"L{f['level']}")}


@pytest.fixture
def h():
    return make_v3_harness()


def run(h, request, actor="default"):
    return h.v3.run_audit.execute(h.admin if actor == "default" else actor, request)


# =================================================================== caso d'uso

class TestHealthyAudit:
    def test_local_scope_l1_l2_passed_zero_rpc_and_saved(self, h):
        h.confirmed_blocks(1)
        doc = run(h, req((1, 0), (1, 1), first=1, last=1))
        assert levels(doc) == {"L1": "passed", "L2": "passed", "L3": "not_requested"}
        assert doc["outcome"] == "passed" and doc["findings"] == []
        assert h.reader.snapshots == 0 and h.reader.reads == 0  # zero chiamate RPC
        assert doc["chain_view"] is None and doc["coverage"]["complete"] is False
        assert h.reports.get(doc["report_id"]) == doc
        assert doc["checked_by"] == ADMIN_LOGIN and doc["source_id"] == "pam-demo"
        assert doc["admin_id"] == h.admin.admin_id
        entry = h.v2.components.audit.recent()[0]
        assert (entry.actor, entry.action, entry.outcome) == (ADMIN_LOGIN, "audit", "passed")
        assert doc["report_id"] in entry.detail

    def test_full_scope_three_blocks_complete_with_chain_reference(self, h):
        h.confirmed_blocks(3)
        doc = run(h, req((2, 1), scope="full"))
        assert levels(doc) == {"L1": "passed", "L2": "passed", "L3": "passed"}
        cov = doc["coverage"]
        assert cov["expected_ids"] == [1, 2, 3] and cov["checked_ids"] == [1, 2, 3]
        assert cov["complete"] is True and doc["range"] == {"first": 1, "last": 3}
        assert doc["requested"] == {"first": 1, "last": None}
        chain = doc["chain_view"]
        assert chain["last_id"] == 3 and chain["contract"] == h.gateway.contract
        assert chain["block_ref"].startswith("0x") and chain["height"] > 0
        assert cov["examined_ids"] == [2]  # L1/L2 solo sui blocchi scelti

    def test_l1_only_on_selected_records(self, h):
        h.confirmed_blocks(1)
        bundle = h.db.blocks.load(1)
        ct = bundle.records[1].ciphertext
        bad = replace(bundle.records[1], ciphertext=bytes([ct[0] ^ 1]) + ct[1:])  # sempre diverso
        h.tamper(1, records=(bundle.records[0], bad))
        assert levels(run(h, req((1, 0))))["L1"] == "passed"
        doc = run(h, req((1, 0), (1, 1)))
        assert codes(doc, "L1") == {("L1", "anomalous", "digest_mismatch", 1, 1)}

    def test_audit_path_never_decrypts_or_signs(self, h, monkeypatch):
        h.confirmed_blocks(2)

        class Forbidden:
            def __getattr__(self, name):
                raise AssertionError(f"{name}: decifratura o firma nel percorso di audit")

            def __call__(self, *a, **k):
                raise AssertionError("decifratura nel percorso di audit")
        monkeypatch.setattr(h.v2.evidence, "open_event", Forbidden())
        monkeypatch.setattr(h.v2.evidence, "_aes", Forbidden())  # AES-GCM: niente decrypt
        monkeypatch.setattr(h.v2.evidence, "_sk", Forbidden())  # chiave privata: niente sign
        doc = run(h, req((1, 0), (2, 2), scope="full"))
        assert doc["outcome"] == "passed"


class TestAnomalies:
    def test_tail_deletion_missing_local_block_preview_fixture(self, h):
        # Fixture della preview: on-chain 1 e 2, locale solo 1.
        h.confirmed_blocks(2)
        h.delete(2)
        doc = run(h, req((1, 0), scope="full"))
        assert doc["levels"]["L3"] == "anomalous"
        assert codes(doc, "L3") == {("L3", "anomalous", "missing_local_block", 2, None)}
        assert doc["coverage"]["missing_ids"] == [2]
        assert 2 in doc["block_ids"]  # il filtro report per blocco include gli ID mancanti
        assert levels(doc)["L1"] == levels(doc)["L2"] == "passed"

    def test_last_of_three_deleted_is_detected(self, h):
        h.confirmed_blocks(3)
        h.delete(3)
        doc = run(h, req((1, 0), scope="full"))
        assert ("L3", "anomalous", "missing_local_block", 3, None) in codes(doc)
        assert doc["range"]["last"] == 3

    def test_middle_deletion_local_scope_predecessor_missing(self, h):
        h.confirmed_blocks(3)
        h.delete(2)
        doc = run(h, req((3, 0)))
        assert levels(doc)["L2"] == "inconclusive"
        assert ("L2", "inconclusive", "predecessor_missing", 3, None) in codes(doc)
        assert {"level": "L2", "block_id": 3, "reason": "predecessor_missing"} in doc["missing_checks"]

    def test_middle_deletion_full_scope_uses_onchain_predecessor(self, h):
        h.confirmed_blocks(3)
        h.delete(2)
        doc = run(h, req((3, 0), scope="full"))
        assert levels(doc)["L2"] == "passed"  # collegamento verificato col riferimento on-chain
        assert codes(doc, "L3") == {("L3", "anomalous", "missing_local_block", 2, None)}

    def test_recomputed_digest_caught_by_l2_and_l3(self, h):
        h.confirmed_blocks(2)
        from app.infrastructure.simulated import _aad, _digest
        bundle = h.db.blocks.load(1)
        r = bundle.records[0]
        forged = replace(r, ciphertext=bytes(len(r.ciphertext)))
        forged = replace(forged, digest=_digest(_aad(forged), forged.nonce, forged.ciphertext, forged.tag))
        h.tamper(1, records=(forged, *bundle.records[1:]))
        doc = run(h, req((1, 0), scope="full"))
        assert levels(doc)["L1"] == "passed"  # digest coerente col record riscritto
        assert ("L2", "anomalous", "merkle_root_mismatch", 1, None) in codes(doc)
        assert ("L3", "anomalous", "hash_mismatch", 1, None) in codes(doc)

    @pytest.mark.parametrize("signature,code", [(b"", "signature_missing"),
                                                (bytes(64), "signature_invalid")])
    def test_signature_removed_or_invalid(self, h, signature, code):
        h.confirmed_blocks(1)
        h.tamper(1, signature=signature)
        doc = run(h, req((1, 0)))
        assert ("L2", "anomalous", code, 1, None) in codes(doc)
        assert doc["outcome"] == "anomalous"


class TestInconclusive:
    def test_rpc_unavailable_keeps_l1_l2(self, h):
        h.confirmed_blocks(2)
        h.reader.unavailable = True
        doc = run(h, req((1, 0), (2, 0), scope="full"))
        assert levels(doc) == {"L1": "passed", "L2": "passed", "L3": "inconclusive"}
        assert doc["chain_view"] is None and doc["chain_error"].startswith("rpc_unavailable")
        assert doc["coverage"]["complete"] is False
        assert doc["coverage"]["unchecked_ids"] == [1, 2]
        assert codes(doc, "L3") == {("L3", "inconclusive", "rpc_unavailable", 1, None),
                                    ("L3", "inconclusive", "rpc_unavailable", 2, None)}
        assert doc["outcome"] == "inconclusive"

    def test_rpc_interrupted_halfway_keeps_proven_anomaly(self, h):
        h.confirmed_blocks(3)
        header = h.db.blocks.load(1).header
        h.tamper(1, header=replace(header, closed_at=header.closed_at.replace(year=2025)))
        h.reader.fail_after = 1  # la prima lettura riesce, poi l'RPC cade
        doc = run(h, req((2, 0), scope="full"))
        l3 = codes(doc, "L3")
        assert l3 == {("L3", "anomalous", "hash_mismatch", 1, None),
                      ("L3", "inconclusive", "rpc_unavailable", 2, None),
                      ("L3", "inconclusive", "rpc_unavailable", 3, None)}
        assert doc["chain_error"].startswith("rpc_interrupted")
        assert doc["levels"]["L3"] == "anomalous"
        assert doc["coverage"]["checked_ids"] == [1]

    def test_view_invalidated_is_inconclusive(self, h):
        h.confirmed_blocks(2)
        h.reader.invalidate_after = 0
        doc = run(h, req((1, 0), scope="full"))
        assert levels(doc)["L3"] == "inconclusive"
        assert "ViewInvalidated" in doc["chain_error"]

    def test_failed_anchor_diagnostic_l3_inconclusive(self, h):
        h.confirmed_blocks(2)
        h.fail_next_anchor(3)
        with pytest.raises(CycleBusy) as busy:
            run(h, req((3, 0), scope="full"))
        assert str(busy.value) == "diagnostic_required"
        doc = run(h, req((3, 0), (3, 1), scope="full", mode="diagnostic"))
        assert levels(doc) == {"L1": "passed", "L2": "passed", "L3": "inconclusive"}
        assert ("L3", "inconclusive", "unconfirmed", 3, None) in codes(doc)
        assert doc["mode"] == "diagnostic"

    def test_store_failure_midway_gives_partial_report(self, h):
        h.confirmed_blocks(3)
        h.store.fail_reads_after = 3
        doc = run(h, req((3, 0), scope="full"))
        assert doc["interrupted"].startswith("store_error")
        assert "audit_interrupted" in doc["level_reasons"]["L3"]
        assert doc["outcome"] == "inconclusive"
        assert h.reports.get(doc["report_id"]) is not None

    def test_reservation_lost_on_release_marks_report_interrupted(self, h):
        h.confirmed_blocks(1)
        h.store.lose_reservation = True
        doc = run(h, req((1, 0)))
        assert doc["interrupted"].startswith("reservation_lost")
        assert doc["outcome"] == "inconclusive"


class TestCoordination:
    def test_double_audit_409(self, h):
        h.confirmed_blocks(1)
        with h.store.audit("ordinary"):
            with pytest.raises(CycleBusy) as busy:
                run(h, req((1, 0)))
        assert str(busy.value) == "audit_running"
        assert run(h, req((1, 0)))["outcome"] == "passed"  # rilasciata la prenotazione

    def test_audit_excludes_new_submissions_and_publications(self, h):
        h.confirmed_blocks(1)
        with h.store.audit("ordinary"):
            assert not h.db.gate_open()
            assert h.db.anchors.claim_due(h.v2.clock()) is None
        assert h.db.gate_open()

    def test_pending_anchor_blocks_audit(self, h):
        h.submit(1)
        with pytest.raises(CycleBusy) as busy:
            run(h, req((1, 0)))
        assert str(busy.value) == "anchoring_in_progress"

    def test_diagnostic_refused_when_registry_is_healthy(self, h):
        h.confirmed_blocks(1)
        with pytest.raises(CycleBusy) as busy:
            run(h, req((1, 0), mode="diagnostic"))
        assert str(busy.value) == "diagnostic_not_allowed"


class TestAuthorizationAndValidation:
    def test_anonymous_and_inactive(self, h):
        h.confirmed_blocks(1)
        with pytest.raises(AuditUnauthorized):
            run(h, req((1, 0)), actor=None)
        h.v2.components.auth._store.set_active(ADMIN_LOGIN, False)
        inactive = h.v2.components.auth._store.by_login(ADMIN_LOGIN)
        with pytest.raises(AuditForbidden):
            run(h, req((1, 0)), actor=inactive)
        with pytest.raises(AuditUnauthorized):
            h.v3.events.execute(None)
        assert h.store.cycles == 0

    @pytest.mark.parametrize("request_,code", [
        (req(), "empty_selection"),
        (req((2, 0), first=1, last=1), "selection_outside_range"),
        (req((1, 0), first=2), "selection_outside_range"),
        (req((1, 0), first=2, last=1), "invalid_range"),
        (req((1, 0), first=0), "invalid_range"),
        (req((1, 0), scope="everything"), "invalid_scope"),
        (req((1, 0), mode="force"), "invalid_mode"),
        (req((1, 9)), "unknown_event"),
        (req((7, 0), last=9), "unknown_block"),
    ])
    def test_invalid_requests(self, h, request_, code):
        h.confirmed_blocks(1)
        with pytest.raises(AuditRequestInvalid) as exc:
            run(h, request_)
        assert exc.value.code == code
        assert h.reports.recent()[1] == 0
        assert h.v2.components.audit.recent()[0].outcome == "rejected"

    def test_report_write_error(self, h):
        h.confirmed_blocks(1)
        h.reports.fail_next_save = True
        with pytest.raises(ReportNotSaved) as exc:
            run(h, req((1, 0)))
        assert exc.value.document["levels"]["L1"] == "passed"
        assert h.reports.recent()[1] == 0
        assert h.v2.components.audit.recent()[0].outcome == "report_not_saved"


class TestListEvents:
    def test_order_pagination_and_fields(self, h):
        h.confirmed_blocks(3)  # 2 + 3 + 2 eventi
        page = h.v3.events.execute(h.admin, offset=1, limit=3)
        assert page["total"] == 7
        assert [(i["block_id"], i["position"]) for i in page["items"]] == [(1, 1), (2, 0), (2, 1)]
        item = page["items"][0]
        assert item["declared_admin_id"] == "ext-17" and item["submission_id"] == "v2-001"
        assert item["anchor_status"] == "confirmed" and item["metadata"] == {"host": "pam01"}
        assert "payload" not in item and "ciphertext" not in item

    def test_filters(self, h):
        h.confirmed_blocks(3)
        by_block = h.v3.events.execute(h.admin, block_id=2)
        assert by_block["total"] == 3 and {i["block_id"] for i in by_block["items"]} == {2}
        by_sub = h.v3.events.execute(h.admin, submission_id="v2-003")
        assert by_sub["total"] == 2
        assert h.v3.events.execute(h.admin, source_id="altro")["total"] == 0

    @pytest.mark.parametrize("kw", [{"limit": 0}, {"limit": 101}, {"offset": -1}, {"block_id": 0}])
    def test_limits(self, h, kw):
        with pytest.raises(AuditRequestInvalid):
            h.v3.events.execute(h.admin, **kw)


# =================================================================== HTTP

@pytest.fixture
def client(h):
    with TestClient(h.app(), base_url="http://testserver") as c:
        yield c


def login(client):
    page = client.get("/login")
    csrf = re.search(r'name=csrf value="([^"]+)"', page.text).group(1)
    r = client.post("/auth/login", data={"login": ADMIN_LOGIN, "password": ADMIN_PASSWORD,
                                         "csrf": csrf}, follow_redirects=False)
    assert r.status_code == 303
    return {"X-CSRF-Token": csrf_for(client.cookies.get(SESSION_COOKIE))}


BODY = {"first": 1, "last": 1, "scope": "local", "mode": "ordinary",
        "selection": [{"block_id": 1, "position": 0}]}


class TestHttp:
    def test_anonymous_401_on_both_routes(self, client, h):
        h.confirmed_blocks(1)
        assert client.get("/api/v3/admin/events").status_code == 401
        r = client.post("/api/v3/admin/audits", json=BODY)
        assert r.status_code == 401 and r.json() == {"error": "unauthorized"}
        assert h.store.cycles == 0

    def test_audit_200_report_id_stable_and_retrievable(self, client, h):
        h.confirmed_blocks(1)
        headers = login(client)
        r = client.post("/api/v3/admin/audits", json=BODY, headers=headers)
        assert r.status_code == 200, r.text
        data = r.json()
        assert data["report_id"] == data["report"]["report_id"]
        assert h.reports.get(data["report_id"]) == data["report"]
        assert r.headers["cache-control"] == "no-store"

    def test_partial_report_still_200(self, client, h):
        h.confirmed_blocks(2)
        h.reader.unavailable = True
        headers = login(client)
        body = {**BODY, "last": None, "scope": "full"}
        r = client.post("/api/v3/admin/audits", json=body, headers=headers)
        assert r.status_code == 200
        assert r.json()["report"]["levels"]["L3"] == "inconclusive"

    @pytest.mark.parametrize("headers", [{}, {"X-CSRF-Token": "sbagliato"}])
    def test_wrong_csrf_403(self, client, h, headers):
        h.confirmed_blocks(1)
        login(client)
        r = client.post("/api/v3/admin/audits", json=BODY, headers=headers)
        assert r.status_code == 403 and r.json() == {"error": "csrf"}
        assert h.store.cycles == 0

    def test_expired_session_401(self, client, h):
        h.confirmed_blocks(1)
        headers = login(client)
        later(h, 9)
        assert client.post("/api/v3/admin/audits", json=BODY, headers=headers).status_code == 401
        assert client.get("/api/v3/admin/events").status_code == 401

    def test_revoked_session_401(self, client, h):
        h.confirmed_blocks(1)
        headers = login(client)
        token = client.cookies.get(SESSION_COOKIE)
        client.post("/auth/logout", data={"csrf": headers["X-CSRF-Token"]}, follow_redirects=False)
        client.cookies.set(SESSION_COOKIE, token)
        assert client.post("/api/v3/admin/audits", json=BODY, headers=headers).status_code == 401

    def test_409_double_audit_and_reason(self, client, h):
        h.confirmed_blocks(1)
        headers = login(client)
        with h.store.audit("ordinary"):
            r = client.post("/api/v3/admin/audits", json=BODY, headers=headers)
        assert r.status_code == 409
        assert r.json() == {"error": "cycle_busy", "reason": "audit_running"}

    @pytest.mark.parametrize("body,code", [
        ({**BODY, "selection": []}, "empty_selection"),
        ({**BODY, "selection": [{"block_id": 2, "position": 0}]}, "selection_outside_range"),
        ({**BODY, "first": 3, "last": 2}, "invalid_range"),
        ({**BODY, "first": True}, "invalid_first"),
        ({**BODY, "extra": 1}, "unknown_field"),
        ({**BODY, "selection": [{"block_id": 1}]}, "invalid_selection"),
        ([], "invalid_body"),
    ])
    def test_422(self, client, h, body, code):
        h.confirmed_blocks(1)
        headers = login(client)
        r = client.post("/api/v3/admin/audits", json=body, headers=headers)
        assert r.status_code == 422, r.text
        assert r.json()["code"] == code

    def test_invalid_json_422(self, client, h):
        headers = login(client)
        r = client.post("/api/v3/admin/audits", content=b"{no", headers={
            **headers, "content-type": "application/json"})
        assert r.status_code == 422 and r.json()["code"] == "invalid_json"

    def test_report_write_error_503_without_navigation_id(self, client, h):
        h.confirmed_blocks(1)
        headers = login(client)
        h.reports.fail_next_save = True
        r = client.post("/api/v3/admin/audits", json=BODY, headers=headers)
        assert r.status_code == 503
        assert r.json()["error"] == "report_not_saved" and "report_id" not in r.json()

    def test_events_api(self, client, h):
        h.confirmed_blocks(2)
        login(client)
        r = client.get("/api/v3/admin/events", params={"block_id": 2, "limit": 2})
        assert r.status_code == 200
        data = r.json()
        assert data["total"] == 3 and len(data["items"]) == 2
        assert client.get("/api/v3/admin/events", params={"limit": 101}).status_code == 422
        assert client.get("/api/v3/admin/events", params={"block_id": "x"}).status_code == 422

    def test_not_configured_503(self, h):
        app = h.v2.app()
        from app.adapters.api import v3_verify
        app.include_router(v3_verify.router)
        with TestClient(app) as c:
            assert c.get("/api/v3/admin/events").status_code == 503

    def test_authorized_recovery_requires_csrf_and_keeps_gate_closed(self, client, h):
        h.confirmed_blocks(1)
        h.fail_next_anchor(2)
        headers = login(client)
        assert client.post("/api/v2/admin/recover").status_code == 403
        r = client.post("/api/v2/admin/recover", headers=headers)
        assert r.status_code == 200
        assert h.db.state.jobs[2].status == "failed" and not h.db.gate_open()
        doc = client.post("/api/v3/admin/audits", headers=headers, json={
            "selection": [{"block_id": 2, "position": 0}], "scope": "full",
            "mode": "diagnostic"}).json()["report"]
        assert ("L3", "inconclusive", "unconfirmed", 2, None) in codes(doc)


class TestPreview:
    """La preview di sviluppo resta allineata alle rotte vere (scenari del mockup)."""

    def test_scenarios_and_verify_to_report(self):
        from app.infrastructure.v3_audit_preview import SCENARIOS, create_preview_app
        with TestClient(create_preview_app()) as c:
            assert c.get("/v3-preview/").status_code == 200
            assert c.get("/v3-preview/static/verify/page.mjs").status_code == 200
            assert c.post("/v3-preview/api/login", json={
                "login": "demo-admin", "password": "trustlog-demo"}).status_code == 200
            csrf = {"X-CSRF-Token": c.get("/v3-preview/api/session").json()["csrf_token"]}
            expected = {"normal": "passed", "failed": "inconclusive", "pending": None,
                        "offline": "inconclusive", "missing": "anomalous"}
            for name in SCENARIOS:
                assert c.post(f"/v3-preview/api/scenario/{name}", headers=csrf).status_code == 200
                mode = "diagnostic" if name == "failed" else "ordinary"
                r = c.post("/api/v3/admin/audits", headers=csrf, json={
                    "selection": [{"block_id": 1, "position": 0}], "scope": "full", "mode": mode})
                if expected[name] is None:
                    assert r.status_code == 409  # gate chiuso durante l'ancoraggio
                    continue
                assert r.status_code == 200, (name, r.text)
                assert r.json()["report"]["levels"]["L3"] == expected[name]
                rid = r.json()["report_id"]
                assert c.get(f"/v3-preview/api/reports/{rid}").json()["report_id"] == rid


class TestKitContract:
    """Il rapporto rispetta il formato del kit (fixtures.json) letto da reports/page.mjs."""

    def test_report_has_kit_fields(self, h):
        import json
        from pathlib import Path
        fixture = json.loads((Path(__file__).resolve().parents[1] / "app" / "static" / "v3"
                              / "shared" / "fixtures.json").read_text(encoding="utf-8"))
        sample = fixture["inconclusive"]
        h.confirmed_blocks(2)
        h.reader.unavailable = True
        doc = run(h, req((1, 0), scope="full"))
        assert set(sample) <= set(doc)
        assert set(sample["coverage"]) <= set(doc["coverage"])
        assert set(doc["levels"]) == set(sample["levels"]) == {"L1", "L2", "L3"}
        assert set(doc["findings"][0]) == set(sample["findings"][0])
        assert doc["findings"][0]["level"] == 3 and doc["findings"][0]["code"] == "rpc_unavailable"
        assert isinstance(doc["admin_id"], int) and doc["source_id"] == "pam-demo"


class TestQasAuditLog:
    """Righe della matrice QAS (guida V3 p. 12) assegnate anche all'audit-log."""

    def test_qas4_failed_block_without_signature_flagged_zero_publications(self, h):
        h.confirmed_blocks(2)
        h.fail_next_anchor(3)
        before = (h.gateway.prepared, h.gateway.broadcasts, dict(h.gateway.contract_state))
        h.tamper(3, signature=b"")
        doc = run(h, req((3, 0), scope="full", mode="diagnostic"))
        assert ("L2", "anomalous", "signature_missing", 3, None) in codes(doc)
        assert doc["levels"]["L2"] == "anomalous"
        assert (h.gateway.prepared, h.gateway.broadcasts, h.gateway.contract_state) == (
            before[0], before[1], before[2])  # zero chiamate di pubblicazione

    def test_qas5_five_attempts_30s_gate_closed_no_new_registration(self, client, h):
        from tests.test_v2_api import submit  # stesso helper della suite V2
        assert submit(client).status_code == 201
        h.gateway.fail_broadcasts = 5
        for attempt in range(1, 6):
            assert h.v2.worker.run_once() == "retry"
            job = h.db.state.jobs[1]
            assert job.attempts == attempt
            assert job.next_at - h.v2.clock() == timedelta(seconds=30)  # orologio simulato
            h.v2.clock.advance(31)
        assert h.db.state.jobs[1].status == "failed"  # allarme finale dopo cinque tentativi
        assert not h.db.gate_open()
        assert h.v2.worker.run_once() == "idle"  # nessun sesto tentativo automatico
        body = fixture_body()
        body["submission_id"] = "v2-002"
        assert submit(client, body).status_code == 503  # nessuna nuova registrazione
        assert submit(client).status_code == 200  # replica identica: ricevuta esistente (QAS-7)
        assert h.gateway.contract_state == {} and len(h.db.state.blocks) == 1

    def test_qas13_declared_fields_and_trustlog_account_are_distinct(self, client, h):
        h.confirmed_blocks(1)
        login(client)
        item = client.get("/api/v3/admin/events").json()["items"][0]
        assert (item["declared_admin_id"], item["action_type"]) == ("ext-17", "login")
        assert (item["source_id"], item["submission_id"], item["block_id"]) == ("pam-demo", "v2-001", 1)
        headers = {"X-CSRF-Token": csrf_for(client.cookies.get(SESSION_COOKIE))}
        doc = client.post("/api/v3/admin/audits", json=BODY, headers=headers).json()["report"]
        assert doc["checked_by"] == ADMIN_LOGIN != item["declared_admin_id"]


def test_local_ids_read_in_pages_under_same_cycle(h, monkeypatch):
    import app.application.use_cases.v3_audit as audit
    monkeypatch.setattr(audit, "ID_PAGE", 2)
    h.confirmed_blocks(5)
    h.fail_next_anchor(6)  # coda locale oltre l'ultimo ID on-chain
    calls = []
    from app.infrastructure.v3_simulated import _Read
    original = _Read.local_ids
    monkeypatch.setattr(_Read, "local_ids", lambda self, a, b: calls.append((a, b)) or original(self, a, b))
    doc = run(h, req((1, 0), scope="full", mode="diagnostic"))
    assert calls == [(1, 2), (3, 4), (5, 5), (6, None)]
    assert doc["coverage"]["expected_ids"] == [1, 2, 3, 4, 5, 6]
    assert h.store.cycles == 1
