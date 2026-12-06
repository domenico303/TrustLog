"""Run in the disposable integration DB, with the Playwright Chromium browser."""
import base64
import hashlib
import json
import ssl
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
from cryptography import x509
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey
from playwright.sync_api import expect, sync_playwright
from psycopg import sql

BASE = "https://127.0.0.1:8765"


@contextmanager
def server(directory):
    proc = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app",
                             "--ssl-keyfile", str(directory / "tls.key"),
                             "--ssl-certfile", str(directory / "tls.pem"),
                             "--host", "127.0.0.1", "--port", "8765"])
    try:
        until = time.monotonic() + 40
        while time.monotonic() < until:
            if proc.poll() is not None:
                raise RuntimeError("Backend exited during startup")
            try:
                with urlopen(BASE + "/openapi.json", timeout=1, context=ssl.create_default_context(cafile=str(directory / "tls.pem"))) as response:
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


class FixtureChainReader:
    """Fixed reference copied before the isolated local deletion."""
    def snapshot(self):
        from app.application.ports.v3 import ChainView

        ref = Path(os.environ["DEMO_CHAIN_REFERENCE"])
        if not ref.is_file():
            raise ConnectionError("isolated RPC offline")
        return ChainView(31337, "0x" + "12" * 20, 1, "0x" + "34" * 32, 2)

    def hash_at(self, view, block_id):
        hashes = json.loads(Path(os.environ["DEMO_CHAIN_REFERENCE"]).read_text())
        value = hashes.get(str(block_id))
        return bytes.fromhex(value) if value else None


def flow(directory):
    chain_file = directory / "chain-reference.json"
    os.environ["DEMO_CHAIN_REFERENCE"] = str(chain_file)
    os.environ["PYTHONPATH"] = str(Path(__file__).parent.resolve()) + os.pathsep + os.environ.get("PYTHONPATH", "")
    os.environ["TRUSTLOG_V3_CHAIN_READER_FACTORY"] = "integrated_console:FixtureChainReader"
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
    os.environ.update(APP_ENV="production", TRUSTLOG_COOKIE_SECURE="true",
                      TRUSTLOG_ADAPTERS="postgres", TRUSTLOG_WORKER="on",
                      TRUSTLOG_WORKER_INTERVAL="0.2", TRUSTLOG_SOURCE_ID="pam-demo",
                      TRUSTLOG_GATEWAY_FACTORY="app.infrastructure.simulated:SimulatedAnchorGateway")
    subprocess.run([sys.executable, "-m", "app.infrastructure.create_admin", "--login",
                    "integration-admin", "--password-stdin"], input=password+"\n", text=True, check=True)
    cert = directory / "tls.pem"
    subprocess.run(["openssl", "req", "-x509", "-nodes", "-newkey", "rsa:2048",
                    "-keyout", str(directory / "tls.key"), "-out", str(cert), "-days", "1",
                    "-subj", "/CN=127.0.0.1", "-addext", "subjectAltName=IP:127.0.0.1"],
                   check=True, stderr=subprocess.PIPE)
    os.environ["NODE_EXTRA_CA_CERTS"] = str(cert)
    public = x509.load_pem_x509_certificate(cert.read_bytes()).public_key()
    spki = public.public_bytes(serialization.Encoding.DER, serialization.PublicFormat.SubjectPublicKeyInfo)
    pin = base64.b64encode(hashlib.sha256(spki).digest()).decode()
    with sync_playwright() as pw:
        browser = pw.chromium.launch(args=["--ignore-certificate-errors-spki-list=" + pin])
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(20000)
        api = context.request
        with server(directory) as routes:
            for method, suffix in (("get", "dashboard"), ("get", "events"), ("post", "audits"),
                                   ("get", "blocks"), ("get", "reports"), ("get", "reports/{report_id}"),
                                   ("post", "blocks/{block_id}/recover")):
                assert method in routes["/api/v3/admin/" + suffix], suffix
                url = BASE + "/api/v3/admin/" + suffix.replace("{report_id}", "absent").replace("{block_id}", "2")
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
            cookie = next(c for c in context.cookies() if c["name"] == "trustlog_session")
            assert cookie["secure"] and cookie["httpOnly"]
            # Inject a terminal worker outcome only in this disposable schema.
            with psycopg.connect() as conn:
                conn.execute("""CREATE FUNCTION fail_demo_anchor() RETURNS trigger LANGUAGE plpgsql AS $$
                    BEGIN
                        IF NEW.block_id = 2 THEN
                            NEW.status := 'failed';
                            NEW.attempts := 5;
                            NEW.last_error := 'RPC timeout (fixture)';
                        END IF;
                        RETURN NEW;
                    END $$""")
                conn.execute("""CREATE TRIGGER demo_failure BEFORE INSERT ON v2_anchors
                                FOR EACH ROW EXECUTE FUNCTION fail_demo_anchor()""")
            payload["submission_id"] = "recover-demo-2"
            receipt = api.post(BASE+"/api/v2/submissions", data=payload,
                               headers={"Authorization": "Bearer "+source_key})
            assert receipt.status == 201 and receipt.json()["block_id"] == 2, receipt.text()
            recover = BASE+"/api/v3/admin/blocks/2/recover"
            assert api.post(recover).status == 403
            page.goto(BASE + "/console/#dashboard")
            incident = page.locator("section.alert").filter(has_text="Blocco 2")
            expect(incident).to_contain_text("RPC timeout")
            if Path("/results").is_dir():
                page.screenshot(path="/results/simulated-failed.png")
            with page.expect_response(lambda r: r.url == recover and r.request.method == "POST") as result:
                incident.get_by_role("button", name="Riprova ancoraggio").click()
            assert result.value.status == 202
            expect(page.locator("article").filter(has_text="Blocco 2")).to_be_visible(timeout=45000)
            with psycopg.connect() as conn:
                assert conn.execute("""SELECT status, acquisition_open FROM v2_anchors
                                       CROSS JOIN v2_chain_state WHERE block_id=2 AND singleton""").fetchall() == [
                                           ("confirmed", True)]
                hashes = conn.execute("SELECT block_id, encode(block_hash, 'hex') FROM v2_blocks").fetchall()
                chain_file.write_text(json.dumps(dict(hashes)))
            headers = {"X-CSRF-Token": api.get(BASE + "/api/v2/admin/session").json()["csrf_token"]}
            body = {"first": 1, "last": None, "mode": "ordinary", "scope": "full",
                    "selection": [{"block_id": 1, "position": 0}]}

            def check_full(label, verdict):
                result = api.post(BASE+"/api/v3/admin/audits", headers=headers, data=body)
                assert result.status == 200, result.text()
                doc = result.json()["report"]
                assert doc["levels"] == {"L1": "passed", "L2": "passed", "L3": verdict}, doc
                page.goto(BASE + "/console/#reports?report_id=" + doc["report_id"])
                expect(page.locator("#detail h2")).to_contain_text(doc["report_id"])
                if Path("/results").is_dir():
                    page.screenshot(path=f"/results/simulated-{label}.png")
                return doc

            check_full("full", "passed")
            with psycopg.connect() as conn:
                # The isolated data set loses its tail but the reference still covers block 2.
                assert conn.execute("SELECT current_schema()").fetchone()[0].startswith("console_")
                conn.execute("UPDATE v2_chain_state SET last_block_id=1 WHERE singleton")
                conn.execute("DELETE FROM v2_anchors WHERE block_id=2")
                conn.execute("DELETE FROM v2_events WHERE block_id=2")
                conn.execute("DELETE FROM v2_blocks WHERE block_id=2")
            assert check_full("missing-tail", "anomalous")["coverage"]["missing_ids"] == [2]
            chain_file.unlink()
            check_full("offline", "inconclusive")
            page.goto(BASE + "/console/#reports?report_id=" + rid)
        with server(directory):
            page.reload()
            expect(page.locator("#detail h2")).to_contain_text(rid)
            assert api.get(report_url).json() == report
            page.get_by_role("button", name="Esci").click()
            expect(page.locator("input[name=login]")).to_be_visible()
            assert api.get(report_url).status == 401
        browser.close()
    print("OK: seven routes, HTTPS, authorized recovery of the same block, Chromium login, dashboard, selected events, CSRF, local L1/L2, "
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
