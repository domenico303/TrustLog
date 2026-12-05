"""Preview locale della schermata Verifica con backend reale e adattatori simulati.

SOLO SVILUPPO. Non sostituisce la shell del kit (index.html e shared/ di Domenico):
serve a provare dal browser il percorso login → verifica → report con ID usando le
vere rotte ``/api/v3/admin/events`` e ``/api/v3/admin/audits``. Nessuna chiave reale,
nessuna transazione, nessun PostgreSQL.

    cd backend
    python -m app.infrastructure.v3_audit_preview      # http://127.0.0.1:8766/v3-preview/

Credenziali dimostrative: demo-admin / trustlog-demo. Gli scenari riproducono il
mockup approvato: normal, failed, pending, offline, missing.

Rotte presenti solo qui (segnaposto dei branch Database e Blockchain):
``GET /api/v3/admin/dashboard`` ridotta e ``GET /v3-preview/api/reports/{id}``.
"""

from __future__ import annotations

import hmac
from dataclasses import dataclass, field
from pathlib import Path

from fastapi import Request
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

from app.adapters.api import v3_verify
from app.adapters.api.v2_admin import CSRF_HEADER, SESSION_COOKIE, csrf_for
from app.application.use_cases.v2_admin_auth import InvalidCredentials, LoginThrottled
from app.domain.v2 import EventV2, SubmissionV2
from app.infrastructure.bootstrap import Container, V2Ports, V2Settings, build_v2_components
from app.infrastructure.simulated import (
    InMemoryPersistence,
    SimulatedAnchorGateway,
    SimulatedEvidenceService,
)
from app.infrastructure.v3_audit_wiring import install, simulated_v3_audit
from app.infrastructure.v3_simulated import delete_block
from app.main import create_app

STATIC = Path(__file__).resolve().parents[1] / "static" / "v3" / "verify"
SCENARIOS = ("normal", "failed", "pending", "offline", "missing")
DEMO_LOGIN, DEMO_PASSWORD = "demo-admin", "trustlog-demo"
API_KEY = "preview-only-source-key-" + "0" * 16


@dataclass
class PreviewState:
    scenario: str = "failed"
    db: InMemoryPersistence | None = None
    reports: object | None = None
    events: list[int] = field(default_factory=lambda: [2, 3, 2])


def _submission(n: int, size: int) -> SubmissionV2:
    from datetime import UTC, datetime
    return SubmissionV2("pam-demo", f"v2-{n:03d}", tuple(
        EventV2(f"e{i + 1}", datetime(2026, 12, 1, 9 + n, i, tzinfo=UTC), f"ext-{16 + n}",
                ("login", "sudo", "logout")[i % 3], {"step": i}, {"host": f"pam0{n}"})
        for i in range(size)))


def build(app, state: PreviewState, scenario: str, keep: InMemoryPersistence | None = None):
    db = InMemoryPersistence()
    if keep is not None:  # conserva account e sessioni tra un cambio di scenario e l'altro
        db.state.admins, db.state.sessions = keep.state.admins, keep.state.sessions
    evidence = SimulatedEvidenceService()
    gateway = SimulatedAnchorGateway()
    settings = V2Settings(app_env="development", adapters="simulated", worker=True,
                          cookie_secure=False)
    ports = V2Ports(db.blocks, db.anchors, db.admins, evidence, gateway, anchor_info=db.anchors)
    v2 = build_v2_components(settings, ports, API_KEY, sleep=lambda s: None)
    v2.worker_loop = None
    if keep is None:
        v2.auth.create_admin(DEMO_LOGIN, DEMO_PASSWORD)
    v3, store, reader, reports = simulated_v3_audit(v2, db, evidence, gateway)

    confirmed = 2 if scenario in ("failed", "pending") else 3
    for n in range(1, confirmed + 1):
        v2.acquisition.submit(_submission(n, state.events[n - 1]))
        assert v2.worker.run_once() == "confirmed"
    if scenario == "failed":
        v2.acquisition.submit(_submission(3, 2))
        gateway.fail_broadcasts = 5
        for _ in range(5):
            db.state.jobs[3].next_at = None
            v2.worker.run_once()
    elif scenario == "pending":
        v2.acquisition.submit(_submission(3, 2))
        gateway.confirmations_needed = 10**6
        v2.worker.run_once(wait_for_confirmation=False)
    elif scenario == "offline":
        reader.unavailable = True
    elif scenario == "missing":
        delete_block(db, 3)

    app.state.v2 = v2
    install(app, v3)
    state.scenario, state.db, state.reports = scenario, db, reports


def create_preview_app():
    state = PreviewState()
    holder: dict = {}

    def container():
        return Container(register_log=None, close=lambda: None, v2=holder["v2"])

    app = create_app(app_env="development", container_factory=container, register_v3=False)
    build(app, state, state.scenario)
    holder["v2"] = app.state.v2  # il lifespan lo riassegna identico
    app.include_router(v3_verify.router)
    # Tutta la cartella static/v3: verify/page.mjs importa ../shared/model.mjs del kit.
    app.mount("/v3-preview/static", StaticFiles(directory=STATIC.parent), name="v3static")

    def admin_of(request: Request):
        token = request.cookies.get(SESSION_COOKIE)
        admin = request.app.state.v2.auth.resolve(token)
        return (admin, token) if admin else (None, None)

    @app.get("/v3-preview/", include_in_schema=False)
    def shell():
        return FileResponse(STATIC / "preview.html", headers={"Cache-Control": "no-store"})

    @app.get("/v3-preview/api/session", include_in_schema=False)
    def session(request: Request):
        admin, token = admin_of(request)
        if admin is None:
            return JSONResponse({"error": "unauthorized"}, 401)
        return {"login": admin.login, "csrf_token": csrf_for(token),
                "scenario": state.scenario, "scenarios": list(SCENARIOS)}

    @app.post("/v3-preview/api/login", include_in_schema=False)
    async def login(request: Request):
        body = await request.json()
        try:
            grant = request.app.state.v2.auth.login(
                str(body.get("login", "")), str(body.get("password", "")), "preview")
        except (InvalidCredentials, LoginThrottled):
            return JSONResponse({"error": "invalid_credentials"}, 401)
        response = JSONResponse({"login": grant.admin.login})
        response.set_cookie(SESSION_COOKIE, grant.token, httponly=True, samesite="strict", path="/")
        return response

    @app.post("/v3-preview/api/scenario/{name}", include_in_schema=False)
    def scenario(name: str, request: Request):
        admin, token = admin_of(request)
        if admin is None:
            return JSONResponse({"error": "unauthorized"}, 401)
        if not hmac.compare_digest(csrf_for(token), request.headers.get(CSRF_HEADER, "")):
            return JSONResponse({"error": "csrf"}, 403)
        if name not in SCENARIOS:
            return JSONResponse({"error": "unknown_scenario"}, 404)
        build(request.app, state, name, keep=state.db)
        return {"scenario": name}

    @app.get("/api/v3/admin/dashboard", include_in_schema=False)
    def dashboard(request: Request):
        """Segnaposto ridotto della rotta del branch Database."""
        if admin_of(request)[0] is None:
            return JSONResponse({"error": "unauthorized"}, 401)
        db = state.db
        jobs = sorted(db.state.jobs.values(), key=lambda j: j.block_id)
        rows = []
        for j in jobs:
            bundle = db.state.blocks.get(j.block_id)
            rows.append({"block_id": j.block_id, "anchor_status": j.status,
                         "event_count": bundle.header.event_count if bundle else None,
                         "source_id": bundle.header.source_id if bundle else None,
                         "submission_id": bundle.header.submission_id if bundle else None,
                         "reason": j.reason, "attempts": j.attempts,
                         "local": bundle is not None})
        return {"acquisition_open": db.gate_open(), "recent_blocks": rows[::-1],
                "incidents": [r for r in rows if r["anchor_status"] != "confirmed"]}

    @app.get("/v3-preview/api/reports/{report_id}", include_in_schema=False)
    def report(report_id: str, request: Request):
        """Segnaposto della rotta del branch Blockchain: nessuna lettura RPC."""
        if admin_of(request)[0] is None:
            return JSONResponse({"error": "unauthorized"}, 401)
        doc = state.reports.get(report_id)
        return doc if doc else JSONResponse({"error": "report_not_found"}, 404)

    return app


def main() -> None:
    import uvicorn

    uvicorn.run(create_preview_app(), host="127.0.0.1", port=8766, log_level="warning")


if __name__ == "__main__":
    main()
