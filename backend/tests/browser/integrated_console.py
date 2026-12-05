"""Run in the disposable integration DB, with the Playwright Chromium browser."""
import json
import os
import secrets
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path
from urllib.error import URLError
from urllib.request import urlopen
from uuid import uuid4

import psycopg
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

BASE = "http://127.0.0.1:8765"


@contextmanager
def server():
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                             "--host", "127.0.0.1", "--port", "8765"])
    try:
        until = time.monotonic() + 40
        while time.monotonic() < until:
            if proc.poll() is not None:
                raise RuntimeError("Backend exited during startup")
            try:
                with urlopen(BASE + "/openapi.json", timeout=1) as response:
                    routes = json.load(response)["paths"]
                break
            except URLError:
                time.sleep(0.2)
        else:
            raise TimeoutError("Backend did not start")
        yield routes
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.kill()
            proc.wait()


def flow(directory):
    source_key = secrets.token_hex(32)
    password = secrets.token_urlsafe(24)
    seed = Ed25519PrivateKey.generate()
    for var, value in {
        "DB_PASSWORD_FILE": os.environ["PGPASSWORD"].encode(),
        "TRUSTLOG_SOURCE_API_KEY_FILE": source_key.encode(),
        "TRUSTLOG_AES_KEY_FILE": secrets.token_bytes(32),
        "TRUSTLOG_SIGNING_SEED_FILE": seed.private_bytes_raw(),
        "TRUSTLOG_TRUSTED_PUBLIC_KEY_FILE": seed.public_key().public_bytes_raw(),
    }.items():
        path = directory / var
        path.write_bytes(value)
        os.environ[var] = str(path)
    os.environ.update(APP_ENV="development", TRUSTLOG_COOKIE_SECURE="false",
                      TRUSTLOG_ADAPTERS="postgres", TRUSTLOG_WORKER="on",
                      TRUSTLOG_WORKER_INTERVAL="0.2", TRUSTLOG_SOURCE_ID="pam-demo",
                      TRUSTLOG_GATEWAY_FACTORY="app.infrastructure.simulated:SimulatedAnchorGateway")
    subprocess.run([sys.executable, "-m", "app.infrastructure.create_admin", "--login",
                    "integration-admin", "--password-stdin"], input=password+"\n", text=True, check=True)
    with sync_playwright() as pw:
        browser = pw.chromium.launch()
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(20000)
        api = context.request
        with server() as routes:
            for method, suffix in (("get", "dashboard"), ("get", "events"), ("post", "audits"),
                                   ("get", "blocks"), ("get", "reports"), ("get", "reports/{report_id}")):
                assert method in routes["/api/v3/admin/" + suffix], suffix
                url = BASE + "/api/v3/admin/" + suffix.replace("{report_id}", "absent")
                assert api.fetch(url, method=method.upper()).status == 401, suffix
            payload = json.loads(Path("tests/fixtures/v2_contract_submission.json").read_text())
            receipt = api.post(BASE+"/api/v2/submissions", data=payload,
                               headers={"Authorization": "Bearer "+source_key})
            assert receipt.status == 201, receipt.text()

            page.goto(BASE + "/console/#reports")
            page.locator('input[name=login]').fill("integration-admin")
            page.locator('input[name=password]').fill(password)
            page.get_by_role("button", name="Accedi", exact=True).click()
            expect(page.get_by_role("heading", name="Dashboard", exact=True)).to_be_visible()
            # Wait for the worker to commit confirmation before choosing a block.
            confirmed = page.locator("article").filter(has_text="pam-demo")
            confirmed.get_by_role("link", name="Verifica questi log").click(timeout=40000)
            expect(page.locator("input.log:checked")).to_have_count(2)
            assert api.post(BASE+"/api/v3/admin/audits", data={}).status == 403
            page.get_by_role("button", name="Avvia verifica", exact=True).click()
            page.wait_for_url("**/#reports?report_id=*")
            rid = page.url.split("report_id=", 1)[1]
            expect(page.locator("#detail h2")).to_contain_text(rid)
            report_url = BASE + "/api/v3/admin/reports/" + rid
            response = api.get(report_url)
            assert response.status == 200
            report = response.json()
            assert report["levels"] == {"L1":"passed", "L2":"passed", "L3":"not_requested"}, report
            with psycopg.connect() as conn:
                row = conn.execute("SELECT document FROM v3_reports WHERE report_id=%s", (rid,)).fetchone()
                assert row == (report,)
        with server():
            page.reload()
            expect(page.locator("#detail h2")).to_contain_text(rid)
            assert api.get(report_url).json() == report
            page.get_by_role("button", name="Esci").click()
            expect(page.locator("input[name=login]")).to_be_visible()
            assert api.get(report_url).status == 401
        browser.close()
    print("OK: six routes, Chromium login, dashboard, selected events, CSRF, local L1/L2, "
          "persisted report after backend restart and logout.", flush=True)


if __name__ == "__main__":
    with psycopg.connect(autocommit=True) as setup:
        assert setup.execute("SELECT current_database()").fetchone() == ("trustlog_test",)
        schema = "console_" + uuid4().hex
        setup.execute(sql.SQL("CREATE SCHEMA {}").format(sql.Identifier(schema)))
        try:
            setup.execute(sql.SQL("SET search_path TO {}").format(sql.Identifier(schema)))
            for path in sorted(Path("../database/migrations").glob("*.sql")):
                setup.execute(path.read_text(encoding="utf-8-sig"))
            os.environ["PGOPTIONS"] = "-c search_path=" + schema
            with tempfile.TemporaryDirectory() as work:
                flow(Path(work))
        finally:
            setup.execute(sql.SQL("DROP SCHEMA {} CASCADE").format(sql.Identifier(schema)))
