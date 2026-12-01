"""HTTP tests of audit-log V2: FastAPI client, in-memory ports, dummy credentials.

Expected outcomes from the V2 guide (page 7): valid login and logout with revocation;
wrong source token 401; inconsistent identity 403; invalid body 422; new submission
201; identical replay 200; collision 409; new submission while suspended 503. Nothing
is written on any rejection.

From backend/:  python -m pytest tests/test_v2_api.py
"""

from __future__ import annotations

import copy
import json
import re

import pytest
from fastapi.testclient import TestClient

from app.adapters.api.v2_admin import LOGIN_CSRF_COOKIE, SESSION_COOKIE, csrf_for
from app.adapters.api.v2_context import CookiePolicy
from tests.v2_support import ADMIN_LOGIN, ADMIN_PASSWORD, API_KEY, fixture_body, make_harness

AUTH = {"Authorization": f"Bearer {API_KEY}"}


@pytest.fixture
def h():
    return make_harness()


@pytest.fixture
def client(h):
    with TestClient(h.app(), base_url="http://testserver") as c:
        yield c


def submit(client, body=None, headers=AUTH, **kw):
    return client.post("/api/v2/submissions", json=fixture_body() if body is None else body,
                       headers=headers, **kw)


def login(client, login=ADMIN_LOGIN, password=ADMIN_PASSWORD):
    page = client.get("/login")
    csrf = re.search(r'name=csrf value="([^"]+)"', page.text).group(1)
    return client.post("/auth/login", data={"login": login, "password": password, "csrf": csrf},
                       follow_redirects=False)


def session_csrf(client) -> str:
    return csrf_for(client.cookies.get(SESSION_COOKIE))


# ----------------------------------------------------------------------- acquisition

class TestAcquisition:
    def test_new_submission_201_pending(self, client, h):
        r = submit(client)
        assert r.status_code == 201
        assert r.json() == {"source_id": "pam-demo", "submission_id": "v2-001",
                            "event_count": 2, "block_id": 1, "anchor_status": "pending"}
        assert h.db.writes == 1
        stored = h.db.blocks.load(1)
        assert [r.position for r in stored.records] == [0, 1]
        assert [r.event_id for r in stored.records] == ["e1", "e2"]
        assert b"login" not in stored.records[0].ciphertext  # payload encrypted

    def test_identical_replay_200_without_writes_even_with_gate_closed(self, client, h):
        assert submit(client).status_code == 201
        assert not h.db.gate_open()
        r = submit(client)
        assert r.status_code == 200
        assert r.json()["block_id"] == 1 and r.json()["anchor_status"] == "pending"
        assert h.db.writes == 1 and len(h.db.state.blocks) == 1

    def test_replay_same_instant_other_offset_is_identical(self, client, h):
        submit(client)
        body = fixture_body()
        body["events"][0]["timestamp"] = "2026-11-30T10:00:00+01:00"
        body["events"][1]["payload"] = {"action": "logout"}
        assert submit(client, body).status_code == 200
        assert h.db.writes == 1

    def test_replay_reports_current_anchor_status(self, client, h):
        submit(client)
        assert h.worker.run_once() == "confirmed"
        assert submit(client).json()["anchor_status"] == "confirmed"

    @pytest.mark.parametrize("change", [
        lambda b: b["events"][1]["payload"].update(action="sudo"),
        lambda b: b["events"][0].update(timestamp="2026-11-30T09:00:00.000001Z"),
        lambda b: b["events"][0].update(admin_id="ext-18"),
        lambda b: b["events"][0]["metadata"].update(host="db01"),
        lambda b: b["events"].pop(),
        lambda b: b["events"].reverse() or [e.update(timestamp="2026-11-30T09:00:00Z")
                                            for e in b["events"]],
    ])
    def test_same_key_different_content_409(self, client, h, change):
        submit(client)
        body = fixture_body()
        change(body)
        r = submit(client, body)
        assert r.status_code == 409, r.text
        assert h.db.writes == 1

    def test_new_submission_with_gate_closed_503_retry_after(self, client, h):
        submit(client)
        body = fixture_body()
        body["submission_id"] = "v2-002"
        r = submit(client, body)
        assert r.status_code == 503
        assert r.headers["retry-after"] == "30"
        assert h.db.writes == 1

    def test_gate_reopens_after_confirmation_and_block_2_links_to_block_1(self, client, h):
        submit(client)
        h.worker.run_once()
        body = fixture_body()
        body["submission_id"] = "v2-002"
        r = submit(client, body)
        assert r.status_code == 201 and r.json()["block_id"] == 2
        b1, b2 = h.db.blocks.load(1), h.db.blocks.load(2)
        assert b2.header.prev_hash == b1.block_hash
        assert b1.header.prev_hash == bytes(32)

    @pytest.mark.parametrize("headers", [
        {},
        {"Authorization": "Bearer wrong-token"},
        {"Authorization": f"Basic {API_KEY}"},
        {"Authorization": f"Bearer {API_KEY}x"},
        {"Authorization": "Bearer"},
    ])
    def test_missing_or_wrong_source_token_401(self, client, h, headers):
        r = submit(client, headers=headers)
        assert r.status_code == 401
        assert r.headers["www-authenticate"] == "Bearer"
        assert h.db.writes == 0

    def test_authentication_precedes_body_parsing(self, client, h):
        r = client.post("/api/v2/submissions", content=b"{not json", headers={
            "Authorization": "Bearer wrong", "Content-Type": "application/json"})
        assert r.status_code == 401

    def test_source_id_of_another_source_403(self, client, h):
        body = fixture_body()
        body["source_id"] = "other-source"
        assert submit(client, body).status_code == 403
        assert h.db.writes == 0

    def test_mismatch_403_even_if_rest_of_body_invalid(self, client, h):
        assert submit(client, {"source_id": "other", "events": "x"}).status_code == 403

    @pytest.mark.parametrize("mutate", [
        lambda b: b.pop("submission_id"),
        lambda b: b.update(events=[]),
        lambda b: b.update(extra="x"),
        lambda b: b.update(submission_id=""),
        lambda b: b.update(submission_id=" v2-001"),
        lambda b: b["events"][0].pop("admin_id"),
        lambda b: b["events"][0].pop("action_type"),
        lambda b: b["events"][0].update(timestamp="2026-11-30T09:00:00"),  # no offset
        lambda b: b["events"][0].update(timestamp=1764493200),
        lambda b: b["events"][0].update(payload=["not", "object"]),
        lambda b: b["events"][0].update(metadata=None),
        lambda b: b["events"][0].update(timestamp="2026-11-30 09:00:00Z"),
        lambda b: b["events"][0].update(timestamp="2026-11-30T09:00:00.1234567Z"),
        lambda b: b["events"][1].update(event_id="e1"),  # duplicate
        lambda b: b["events"][1].update(timestamp="2026-11-30T08:59:59Z"),  # order
        lambda b: b["events"][0].update(event_id="e\x00"),
        lambda b: b["events"][0]["metadata"].update(host="db\x00"),
        lambda b: b["events"][0]["payload"].update({"k\x00": 1}),
        lambda b: b["events"][0].update(event_id=7),
        lambda b: b.update(events=[b["events"][0]] * 1001),
    ])
    def test_invalid_body_422_without_writes(self, client, h, mutate):
        body = copy.deepcopy(fixture_body())
        mutate(body)
        r = submit(client, body)
        assert r.status_code == 422, r.text
        assert h.db.writes == 0

    @pytest.mark.parametrize("raw", [b"{", b"[]", b'"x"', b'{"source_id": NaN}', b"\xff\xfe"])
    def test_malformed_json_422(self, client, h, raw):
        r = client.post("/api/v2/submissions", content=raw,
                        headers={**AUTH, "Content-Type": "application/json"})
        assert r.status_code == 422
        assert h.db.writes == 0

    def test_body_too_large_413(self, client, h):
        r = client.post("/api/v2/submissions", content=b" " * 1_048_577,
                        headers={**AUTH, "Content-Type": "application/json"})
        assert r.status_code == 413

    def test_failure_mid_persistence_leaves_nothing_and_id_is_reused(self, client, h):
        h.db.fail_on_insert = True
        r = submit(client)
        assert r.status_code == 500 and "block_id" not in r.text
        assert h.db.writes == 0 and not h.db.state.blocks and not h.db.state.jobs
        h.db.fail_on_insert = False
        assert submit(client).json()["block_id"] == 1

    def test_no_unauthenticated_v1_test_route_in_v2_profile(self, client):
        assert client.post("/test/submissions", json={}).status_code in (404, 405)

    def test_lone_surrogate_rejected_422(self, client, h):
        raw = json.dumps(fixture_body()).replace('"login"}', '"\\ud800"}', 1).encode()
        r = client.post("/api/v2/submissions", content=raw,
                        headers={**AUTH, "Content-Type": "application/json"})
        assert r.status_code == 422 and h.db.writes == 0

    def test_v1_test_route_only_in_development(self, h):
        def status(app_env):
            with TestClient(h.app(app_env=app_env), raise_server_exceptions=False) as c:
                return c.post("/test/submissions", json={}).status_code

        assert status("development") != 404  # V1 route registered
        assert status("production") == 404

    def test_service_not_configured_without_lifespan(self, h):
        c = TestClient(h.app())  # no "with": the lifespan does not run
        assert submit(c).status_code == 503
        assert c.get("/api/v2/admin/blocks").status_code == 503


# ----------------------------------------------------------------------- access

class TestAdminAccess:
    def test_anonymous_is_redirected_or_rejected(self, client):
        for path in ("/admin", "/admin/blocks/1"):
            r = client.get(path, follow_redirects=False)
            assert r.status_code == 303 and r.headers["location"] == "/login"
        assert client.get("/api/v2/admin/blocks").status_code == 401
        assert client.post("/api/v2/admin/recover").status_code == 401
        assert client.post("/api/v2/admin/blocks/1/verify").status_code == 401

    def test_login_form(self, client):
        r = client.get("/login")
        assert r.status_code == 200 and 'name=password type=password' in r.text
        assert "httponly" in r.headers["set-cookie"].lower()

    def test_valid_login_sets_hardened_session_cookie(self, client, h):
        r = login(client)
        assert r.status_code == 303 and r.headers["location"] == "/admin"
        cookie = [c for c in r.headers.get_list("set-cookie") if c.startswith(SESSION_COOKIE)][0]
        lowered = cookie.lower()
        assert "httponly" in lowered and "samesite=strict" in lowered and "path=/" in lowered
        page = client.get("/admin")
        assert page.status_code == 200 and ADMIN_LOGIN in page.text
        assert page.headers["cache-control"] == "no-store"
        # the database only holds the token digest
        token = client.cookies.get(SESSION_COOKIE)
        assert token.encode() not in b"".join(h.db.state.sessions)

    def test_secure_cookie_with_https_profile(self):
        h = make_harness()
        h.components.cookies = CookiePolicy(secure=True)
        with TestClient(h.app(), base_url="https://testserver") as c:
            r = login(c)
            cookie = [x for x in r.headers.get_list("set-cookie") if x.startswith(SESSION_COOKIE)][0]
            assert "secure" in cookie.lower()
            assert "strict-transport-security" in r.headers

    @pytest.mark.parametrize("who,password", [
        (ADMIN_LOGIN, "wrong password!!"), ("nobody", ADMIN_PASSWORD), ("", ""),
    ])
    def test_wrong_credentials_generic_401(self, client, who, password):
        r = login(client, who, password)
        assert r.status_code == 401
        assert "Credenziali non valide." in r.text
        assert SESSION_COOKIE not in client.cookies

    def test_login_is_case_insensitive_on_login_name(self, client):
        assert login(client, "  Demo-Admin ").status_code == 303

    def test_disabled_account_rejected_with_same_message(self, client, h):
        h.db.admins.set_active(ADMIN_LOGIN, False)
        r = login(client)
        assert r.status_code == 401 and "Credenziali non valide." in r.text

    def test_disabling_account_invalidates_open_session(self, client, h):
        login(client)
        h.db.admins.set_active(ADMIN_LOGIN, False)
        assert client.get("/api/v2/admin/blocks").status_code == 401

    def test_login_requires_form_csrf(self, client):
        client.get("/login")
        r = client.post("/auth/login", data={"login": ADMIN_LOGIN, "password": ADMIN_PASSWORD,
                                             "csrf": "forged"}, follow_redirects=False)
        assert r.status_code == 403 and SESSION_COOKIE not in client.cookies

    def test_login_attempts_are_limited(self, client):
        for _ in range(5):
            assert login(client, ADMIN_LOGIN, "wrong password!!").status_code == 401
        r = login(client)  # even the right password is refused while throttled
        assert r.status_code == 429 and int(r.headers["retry-after"]) > 0

    def test_throttle_window_expires(self, client, h):
        for _ in range(5):
            login(client, ADMIN_LOGIN, "wrong password!!")
        h.clock.advance(15 * 60 + 1)
        assert login(client).status_code == 303

    def test_logout_revokes_session_and_cookie_reuse_fails(self, client, h):
        login(client)
        token = client.cookies.get(SESSION_COOKIE)
        r = client.post("/auth/logout", data={"csrf": session_csrf(client)},
                        follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/login"
        reuse = {"Cookie": f"{SESSION_COOKIE}={token}"}  # old cookie reused
        assert client.get("/admin", headers=reuse, follow_redirects=False).status_code == 303
        assert client.get("/api/v2/admin/blocks", headers=reuse).status_code == 401

    def test_logout_without_csrf_rejected(self, client):
        login(client)
        assert client.post("/auth/logout", data={"csrf": "x"}).status_code == 403
        assert client.get("/api/v2/admin/blocks").status_code == 200

    def test_login_rotates_session(self, client):
        login(client)
        first = client.cookies.get(SESSION_COOKIE)
        csrf = "c" * 43
        r = client.post("/auth/login",
                        data={"login": ADMIN_LOGIN, "password": ADMIN_PASSWORD, "csrf": csrf},
                        headers={"Cookie": f"{SESSION_COOKIE}={first}; {LOGIN_CSRF_COOKIE}={csrf}"},
                        follow_redirects=False)
        assert r.status_code == 303
        second = r.cookies.get(SESSION_COOKIE)
        assert second and second != first
        assert client.get("/api/v2/admin/blocks",
                          headers={"Cookie": f"{SESSION_COOKIE}={first}"}).status_code == 401
        assert client.get("/api/v2/admin/blocks",
                          headers={"Cookie": f"{SESSION_COOKIE}={second}"}).status_code == 200

    def test_session_expires_server_side(self, client, h):
        login(client)
        h.clock.advance(8 * 3600 + 1)
        assert client.get("/api/v2/admin/blocks").status_code == 401

    def test_password_stored_as_argon2id(self, h):
        assert h.db.admins.by_login(ADMIN_LOGIN).password_hash.startswith("$argon2id$")


# ----------------------------------------------------------------------- console

class TestConsole:
    def test_status_page_shows_blocks_levels_and_tx_hash(self, client, h):
        submit(client)
        h.worker.run_once()
        login(client)
        page = client.get("/admin").text
        tx_hash = h.db.state.jobs[1].tx_hash
        assert "pam-demo" in page and "v2-001" in page and tx_hash in page
        assert page.count(">OK<") == 2 and "coincide" in page
        detail = client.get("/admin/blocks/1").text
        assert "ext-17" in detail and "login" in detail and "logout" in detail

    def test_json_overview_and_verification(self, client, h):
        submit(client)
        login(client)
        blocks = client.get("/api/v2/admin/blocks").json()["blocks"]
        assert blocks[0]["ok"] and blocks[0]["anchor"]["status"] == "pending"
        assert blocks[0]["onchain"] == "absent"
        r = client.post("/api/v2/admin/blocks/1/verify",
                        headers={"X-CSRF-Token": session_csrf(client)})
        assert r.status_code == 200
        assert [lvl["level"] for lvl in r.json()["levels"]] == ["L1", "L2"]
        assert client.post("/api/v2/admin/blocks/9/verify",
                           headers={"X-CSRF-Token": session_csrf(client)}).status_code == 404

    def test_mutating_admin_api_requires_csrf_header(self, client, h):
        submit(client)
        login(client)
        assert client.post("/api/v2/admin/blocks/1/verify").status_code == 403
        assert client.post("/api/v2/admin/recover").status_code == 403

    def test_tampered_record_reported_at_level_1(self, client, h):
        from dataclasses import replace
        submit(client)
        bundle = h.db.blocks.load(1)
        bad = replace(bundle.records[1], ciphertext=bytes([bundle.records[1].ciphertext[0] ^ 1])
                      + bundle.records[1].ciphertext[1:])
        h.db.tamper(1, replace(bundle, records=(bundle.records[0], bad)))
        login(client)
        report = client.post("/api/v2/admin/blocks/1/verify",
                             headers={"X-CSRF-Token": session_csrf(client)}).json()
        l1, _ = report["levels"]
        assert not l1["ok"] and l1["issues"] == [{"code": "digest_mismatch", "position": 1}]

    def test_verification_and_recovery_are_recorded(self, client, h):
        submit(client)
        login(client)
        client.post("/api/v2/admin/blocks/1/verify", headers={"X-CSRF-Token": session_csrf(client)})
        r = client.post("/api/v2/admin/recover", headers={"X-CSRF-Token": session_csrf(client)})
        assert r.json() == {"result": "confirmed"}
        actions = [(e.actor, e.action, e.outcome) for e in h.components.audit.recent()]
        assert (ADMIN_LOGIN, "verify", "ok") in actions
        assert (ADMIN_LOGIN, "recover", "confirmed") in actions
        assert (ADMIN_LOGIN, "login", "ok") in actions

    def test_recover_form_redirects_with_result(self, client, h):
        submit(client)
        login(client)
        r = client.post("/admin/recover", data={"csrf": session_csrf(client)},
                        follow_redirects=False)
        assert r.status_code == 303 and r.headers["location"] == "/admin?recover=confirmed"
        assert "Recupero eseguito: confirmed." in client.get("/admin?recover=confirmed").text
        assert "<script>" not in client.get("/admin?recover=<script>").text

    def test_security_headers(self, client):
        r = client.get("/login")
        assert r.headers["x-frame-options"] == "DENY"
        assert "frame-ancestors 'none'" in r.headers["content-security-policy"]
        docs = client.get("/docs")  # Swagger UI keeps working: no strict CSP there
        assert docs.status_code == 200 and "content-security-policy" not in docs.headers


def test_docs_submission_example_matches_kit_fixture():
    from pathlib import Path
    root = Path(__file__).resolve().parents[2]
    docs = json.loads((root / "docs" / "v2_submission.json").read_text(encoding="utf-8"))
    assert docs == fixture_body()
