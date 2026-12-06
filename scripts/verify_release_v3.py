"""Verify the integrated V3 release on an isolated PostgreSQL instance."""
import csv
import hashlib
import json
import os
import secrets
import subprocess
import sys
import tempfile
from pathlib import Path
from uuid import uuid4
from xml.etree import ElementTree as ET

ROOT = Path(__file__).resolve().parents[1]
RUN_TESTS = r"""
import subprocess
import sys
from xml.etree import ElementTree as ET

def run(*args):
    subprocess.run([sys.executable, *args], check=True)

assert sys.version_info[:2] == (3, 12), sys.version
run("-m", "pip", "install", "--quiet", "-r", "requirements.txt", "pytest", "httpx", "playwright==1.55.0")
try:
    from fastapi.testclient import TestClient
except (RuntimeError, ImportError) as exc:
    if "httpx2" not in str(exc):
        raise
    run("-m", "pip", "install", "--quiet", "httpx2")

print("Collaudo browser con il backend principale e PostgreSQL", flush=True)
run("tests/browser/integrated_console.py")

print("Suite backend integrata", flush=True)
run("-m", "pytest", "-p", "no:cacheprovider", "-ra", "--junitxml=/tmp/backend.xml", "tests")
cases = ET.parse("/tmp/backend.xml").findall(".//testcase")
skipped = {c.get("name") for c in cases if c.find("skipped") is not None}
live = {"test_live_sepolia_readonly_verify_anchored_block", "test_live_sepolia_anchor_and_readback",
        "test_live_v3_reader_on_demo_contract"}
if len(cases) - len(skipped) < 386 or skipped - live:
    sys.exit("Copertura inattesa: " + str(sorted(skipped)))
from pathlib import Path
Path("/results/backend.xml").write_bytes(Path("/tmp/backend.xml").read_bytes())
print(f"Backend: {len(cases)-len(skipped)} superati; {len(skipped)} live saltati.", flush=True)
"""


def integration(root, evidence):
    name = "trustlog-v3-check-" + uuid4().hex[:12]
    with tempfile.TemporaryDirectory() as work:
        config = Path(work) / "compose.json"
        password = secrets.token_hex(32)
        mounts = [
            {"type": "bind", "source": str(root / folder), "target": "/repo/" + folder,
             "read_only": True}
            for folder in ("backend", "database", "docs", "scripts", "blockchain")
            if (root / folder).is_dir()
        ]
        mounts.append({"type": "bind", "source": str(evidence), "target": "/results"})
        config.write_text(json.dumps({"services": {
            "db": {"image": "postgres:16", "environment": {
                "POSTGRES_DB": "trustlog_test", "POSTGRES_USER": "trustlog",
                "POSTGRES_PASSWORD": password}, "tmpfs": ["/var/lib/postgresql/data"],
                "healthcheck": {"test": ["CMD", "pg_isready", "-h", "127.0.0.1",
                    "-U", "trustlog", "-d", "trustlog_test"],
                    "interval": "2s", "timeout": "3s", "retries": 30}},
            "tests": {"image": "mcr.microsoft.com/playwright/python:v1.55.0-noble", "volumes": mounts,
                "working_dir": "/repo/backend", "environment": {
                    "PGHOST": "db", "PGPORT": "5432", "PGUSER": "trustlog",
                    "PGDATABASE": "trustlog_test", "PGPASSWORD": password,
                    "PYTHONDONTWRITEBYTECODE": "1", "PYTHONPATH": "/repo/backend"}}
        }}), encoding="utf-8")
        env = os.environ.copy()
        env.update(COMPOSE_FILE=str(config), COMPOSE_PROJECT_NAME=name)
        def run(args, **kw):
            subprocess.run(args, cwd=root, env=env, check=True, **kw)
        try:
            run(["docker", "compose", "up", "-d", "--wait", "db"])
            run([sys.executable, "scripts/migrate_v3.py", "--database", "trustlog_test"])
            run(["docker", "compose", "run", "--rm", "--no-deps", "-T",
                 "tests", "python", "-"], input=RUN_TESTS.encode("utf-8"))
        finally:
            run(["docker", "compose", "-f", str(config), "-p", name, "down", "-v"])

QAS = {
    "1": ("Digest del record alterato", ["test_rewrite", "test_l1_only_on_selected_records"]),
    "2": ("Riscrittura con digest ricalcolato", ["test_record_rewritten_with_updated_digest_is_caught_by_l2"]),
    "3A": ("Difformita tra prove locali e ancoraggio", ["test_recomputed_digest_caught_by_l2_and_l3"]),
    "3B": ("Blocco intermedio o finale assente, rete interrotta", ["test_last_of_three_deleted_is_detected", "test_middle_deletion_full_scope_uses_onchain_predecessor", "test_rpc_interrupted_halfway_keeps_proven_anomaly"]),
    "4": ("Firma assente e zero pubblicazioni", ["test_qas4_failed_block_without_signature_flagged_zero_publications"]),
    "5": ("Cinque tentativi e gate chiuso", ["test_qas5_five_attempts_30s_gate_closed_no_new_registration"]),
    "6": ("Payload sentinella cifrato nello store", ["test_encrypted_payload_survives_storage_without_cleartext"]),
    "7": ("Replay, collisione e gate chiuso", ["test_identical_replay_200_without_writes_even_with_gate_closed", "test_same_key_different_content_409", "test_new_submission_with_gate_closed_503_retry_after"]),
    "8": ("Cicli esclusivi da due processi e acquisizione sospesa", ["test_second_process_excluded_during_reserved_audit", "test_audit_excludes_new_submissions_and_publications"]),
    "10": ("Riconciliazione dopo arresto o risposta persa", ["test_restart_after_prepare_reuses_signed_bytes_without_second_nonce", "test_lost_receipt_after_broadcast_reconciles_same_tx", "test_delayed_and_duplicated_rpc_responses_produce_at_most_one_valid_anchor"]),
    "11": ("Contratto gateway e sostituzione nel collaudo browser", ["test_publish_confirm_and_read_block_hash", "test_failed_transaction_does_not_advance_counter"]),
    "12": ("Rapporto parziale con esito esplicito", ["test_partial_report_still_200", "test_rpc_unavailable_keeps_l1_l2"]),
    "13": ("Provenienza e account amministrativo distinti", ["test_qas13_declared_fields_and_trustlog_account_are_distinct"]),
}


def benchmark():
    folder = ROOT / "docs/qas9/b5ac174e277e"
    result = json.loads((folder / "result.json").read_text(encoding="utf-8-sig"))
    path = folder / "samples.csv"
    raw = path.read_bytes()
    canonical = raw.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    if result["csv_sha256"] not in [hashlib.sha256(data).hexdigest() for data in (raw, canonical)]:
        raise ValueError("Impronta dei campioni QAS-9 diversa dal verbale")
    with path.open(encoding="utf-8-sig", newline="") as stream:
        rows = list(csv.DictReader(stream))
    durations = sorted(int(r["asgi_to_commit_ns"]) for r in rows)
    assert len(rows) == result["samples"] == 100 and durations[0] > 0
    assert len({r["submission_id"] for r in rows}) == 100
    assert {int(r["block_id"]) for r in rows} == set(range(1, 101))
    assert all(int(r["events"]) == 400 and int(r["payload_bytes_per_event"]) == 2048 for r in rows)
    p95 = durations[94] / 1e9
    assert p95 == result["p95_seconds"] and p95 <= 2 and result["original_http_status"] == 413
    return p95


def main():
    os.chdir(ROOT)
    p95 = benchmark()
    git_dir = Path(subprocess.check_output(["git", "rev-parse", "--absolute-git-dir"], text=True).strip())
    evidence = git_dir / "trustlog-checks" / uuid4().hex
    evidence.mkdir(parents=True)
    js = ["docs/v3-kit/contract-tests.mjs", "backend/app/static/v3/verify/model.test.mjs"]
    subprocess.run(["docker", "run", "--rm", "--network", "none", "-v", f"{ROOT}:/repo:ro",
                    "-w", "/repo", "node:22", "node", "--test", *js], check=True)
    integration(ROOT, evidence)
    cases = ET.parse(evidence / "backend.xml").findall(".//testcase")
    passed = {c.attrib["name"].split("[")[0] for c in cases if not list(c)}
    # Some pytest plugins emit properties or captured output even for successful cases.
    passed.update(c.attrib["name"].split("[")[0] for c in cases
                  if all(c.find(tag) is None for tag in ("error", "failure", "skipped")))
    lines = ["| QAS | Prova | Riscontro |", "|---|---|---|"]
    for key, (description, names) in QAS.items():
        missing = set(names) - passed
        if missing:
            raise RuntimeError(f"QAS-{key}: test mancanti: {sorted(missing)}")
        lines.append(f"| {key} | {description} | " + ", ".join(f"`{name}`" for name in names) + " |")
    lines.insert(11, f"| 9 | Latenza ASGI fino al commit | p95 {p95:.6f} s, 100 invii da 400 eventi. Profilo da 1000 eventi: HTTP 413. |")
    skipped = [c.attrib["name"] for c in cases if c.find("skipped") is not None]
    lines += ["", f"Backend: {len(cases)-len(skipped)} test superati. Test live saltati: " +
              (", ".join(skipped) or "nessuno") + ".",
              "", "Chromium su HTTPS locale: cookie Secure e HttpOnly, POST protetta da CSRF, recupero dello stesso blocco fallito, conferma e riapertura delle acquisizioni. PostgreSQL 16 isolato e gateway simulato.",
              "", "Riproduzione dalla radice: `py -3.12 scripts/verify_release_v3.py`. Il JUnit di ciascuna esecuzione viene salvato nella directory Git locale. Per la lettura reale su Sepolia vedere il verbale della prova live."]
    (evidence / "matrix.md").write_text("\n".join(lines)+"\n", encoding="utf-8")
    print("OK: collaudo, matrice e JUnit in", evidence)
    return evidence


if __name__ == "__main__":
    main()
