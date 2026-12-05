"""Loopback preview of the V3 login against the actual V2 session routes."""
import secrets
from pathlib import Path

from fastapi.responses import RedirectResponse
from fastapi.staticfiles import StaticFiles

from app.infrastructure.bootstrap import Container, V2Ports, V2Settings, build_v2_components
from app.infrastructure.simulated import InMemoryPersistence, SimulatedEvidenceService
from app.main import create_app


def create_preview_app():
    def container():
        db = InMemoryPersistence()
        settings = V2Settings(app_env="development", worker=False, cookie_secure=False)
        ports = V2Ports(db.blocks, db.anchors, db.admins, SimulatedEvidenceService(), None)
        v2 = build_v2_components(settings, ports, secrets.token_hex(32))
        v2.auth.create_admin("demo-admin", "trustlog-demo")
        return Container(register_log=None, close=lambda: None, v2=v2)

    app = create_app(app_env="development", container_factory=container)

    @app.get("/security-preview/", include_in_schema=False)
    def preview():
        return RedirectResponse("/security-assets/login/preview.html")

    static = Path(__file__).resolve().parents[1] / "static" / "v3"
    app.mount("/security-assets", StaticFiles(directory=static), name="security-assets")
    return app


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(create_preview_app(), host="127.0.0.1", port=8767)
