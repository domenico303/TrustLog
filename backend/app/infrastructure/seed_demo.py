"""Initialize demo submissions via the real acquisition endpoint, once per database."""
import json
import os
import sys
import time
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

NAMES = ("Caricamento iniziale", "Test L1", "Test L2", "Test L3")
COMPANIES = ("Aurora Demo", "Levante Demo", "Murgia Demo", "Adriatica Demo")
BASE = "http://127.0.0.1:8000"


def submission(index, source):
    name = NAMES[index]
    company = COMPANIES[index]
    events = [
        {"event_id": f"demo-{index+1}-{i+1}", "timestamp": f"2026-01-15T09:{index:02}:{i:02}Z",
         "admin_id": f"azienda-{index+1}-admin", "action_type": action,
         "payload": {"azienda": company, "operazione": action},
         "metadata": {"azienda": company, "caricamento": name}}
        for i, action in enumerate(("login", "consultazione_registro"))
    ]
    return {"source_id": source, "submission_id": name, "events": events}


def send(document, key):
    request = Request(BASE + "/api/v2/submissions", json.dumps(document).encode(),
                      {"Content-Type": "application/json", "Authorization": "Bearer " + key})
    with urlopen(request, timeout=15) as result:
        return json.load(result)


def populate(conn, mode):
    from app.infrastructure.bootstrap import read_secret, build_anchor_gateway

    # Session-level lock; released automatically if this launcher is interrupted.
    conn.execute("SELECT pg_advisory_lock(43177)")
    conn.execute("CREATE TABLE IF NOT EXISTS trustlog_demo_init (version integer PRIMARY KEY)")
    if conn.execute("SELECT 1 FROM trustlog_demo_init WHERE version=1").fetchone():
        print("Dati demo gia inizializzati.")
        return
    if mode == "sepolia":
        info = build_anchor_gateway().verify_environment()
        if info.get("wallet_address") != info.get("authorized_writer") or not info.get("wallet_balance_wei"):
            raise RuntimeError("Verifica il wallet del writer e il saldo ETH di test.")
        if info["last_anchored_id"] and not conn.execute("SELECT 1 FROM v2_blocks LIMIT 1").fetchone():
            raise RuntimeError("Database nuovo e contratto gia utilizzato: configura un contratto dedicato vuoto.")

    source = os.environ.get("TRUSTLOG_SOURCE_ID", "pam-demo")
    key = read_secret(os.environ.get("TRUSTLOG_SOURCE_API_KEY_FILE", "/run/secrets/source_api_key"))
    for index, name in enumerate(NAMES):
        document = submission(index, source)
        deadline = time.monotonic() + (900 if mode == "sepolia" else 120)
        block = None
        while time.monotonic() < deadline:
            if block is None:
                try:
                    block = send(document, key)["block_id"]
                except HTTPError as exc:
                    if exc.code != 503:
                        raise
                except (URLError, TimeoutError, ConnectionError):
                    pass
            if block is not None:
                row = conn.execute("SELECT status FROM v2_anchors WHERE block_id=%s", (block,)).fetchone()
                if row and row[0] == "confirmed":
                    print(f"{name}: blocco {block} confermato", flush=True)
                    break
            if conn.execute("SELECT 1 FROM v2_anchors WHERE status='failed' LIMIT 1").fetchone():
                raise RuntimeError(f"Ancoraggio fallito durante {name}. Verifica il worker e il gate.")
            time.sleep(2)
        else:
            raise RuntimeError(f"Timeout durante {name}. Controlla il backend e riprova.")
    conn.execute("INSERT INTO trustlog_demo_init VALUES (1)")


if __name__ == "__main__":
    import psycopg
    from app.infrastructure.bootstrap import pg_connection_kwargs
    mode, = sys.argv[1:]
    if mode not in ("simulated", "sepolia"):
        raise SystemExit("Modalita sconosciuta")
    with psycopg.connect(**pg_connection_kwargs(os.environ), autocommit=True) as conn:
        populate(conn, mode)
