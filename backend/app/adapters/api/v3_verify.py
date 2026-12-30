"""API V3 della schermata Verifica (feature/audit-log-v3, guida V3 p. 11).

* ``GET  /api/v3/admin/events``  filtri ``source_id``, ``submission_id``, ``block_id``,
  ``offset``, ``limit`` (1–100); risposta ``items`` e ``total``.
* ``POST /api/v3/admin/audits``  body ``{"first","last","scope","mode","selection"}``;
  200 con ``report_id`` stabile e rapporto (anche parziale), 401 senza sessione, 403
  per CSRF o permessi, 409 ciclo incompatibile, 422 richiesta invalida, 503 se il
  rapporto non è stato salvato.

Sessione e CSRF sono quelli V2 (cookie ``trustlog_session``, header ``X-CSRF-Token``).
La sessione viene risolta prima di leggere il body; l'identità è ricontrollata dal
caso d'uso. Il router è registrato da Domenico nel bootstrap comune.
"""

from __future__ import annotations

import hmac
import json
from typing import Any

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse

from app.adapters.api.v2_admin import CSRF_HEADER, SESSION_COOKIE, csrf_for
from app.adapters.api.v2_context import get_v2
from app.application.ports.inbound import ManageSystemPort
from app.application.ports.v3 import CycleBusy
from app.application.use_cases.v3_audit import (
    MAX_BLOCK_ID,
    AuditForbidden,
    AuditRequest,
    AuditRequestInvalid,
    AuditUnauthorized,
    EventRef,
    ReportNotSaved,
    busy_reason,
)
from app.domain.v2 import Admin

MAX_BODY_BYTES = 256 * 1024
TAGS = ["Administration (V3) · Verifica"]
_NO_STORE = {"Cache-Control": "no-store"}

router = APIRouter()


def _json(data: Any, status: int = 200) -> JSONResponse:
    return JSONResponse(data, status_code=status, headers=_NO_STORE)


def _invalid(code: str, detail: str) -> JSONResponse:
    return _json({"error": "invalid_request", "code": code, "detail": detail}, 422)


def _context(request: Request, mutating: bool):
    """(componenti, admin o None, risposta d'errore o None)."""
    v2 = get_v2(request)
    v3 = getattr(request.app.state, "v3_audit", None)
    if v2 is None or v3 is None:
        return None, None, _json({"error": "service_not_configured"}, 503)
    token = request.cookies.get(SESSION_COOKIE)
    admin: Admin | None = v2.auth.resolve(token)
    if admin is None or not token:
        return None, None, _json({"error": "unauthorized"}, 401)
    if mutating:
        sent = request.headers.get(CSRF_HEADER) or ""
        if not hmac.compare_digest(csrf_for(token).encode(), sent.encode()):
            return None, None, _json({"error": "csrf"}, 403)
    return v3, admin, None


def _int(raw: Any, name: str, *, minimum: int, maximum: int = MAX_BLOCK_ID) -> int:
    if isinstance(raw, bool):
        raise AuditRequestInvalid(f"invalid_{name}", f"{name}: intero atteso")
    if isinstance(raw, str):
        if not raw.isascii() or not raw.isdigit() or len(raw) > 19:
            raise AuditRequestInvalid(f"invalid_{name}", f"{name}: intero atteso")
        raw = int(raw)
    if not isinstance(raw, int) or not minimum <= raw <= maximum:
        raise AuditRequestInvalid(f"invalid_{name}", f"{name}: intero tra {minimum} e {maximum}")
    return raw


def _text(raw: str | None, name: str) -> str | None:
    if raw is None or raw == "":
        return None
    if len(raw) > 128:
        raise AuditRequestInvalid(f"invalid_{name}", f"{name}: al massimo 128 caratteri")
    return raw


@router.get("/api/v3/admin/events", tags=TAGS)
def list_events(request: Request):
    v3, admin, error = _context(request, mutating=False)
    if error:
        return error
    q = request.query_params
    try:
        block = q.get("block_id")
        # Standalone audit previews install only the audit components.
        management: ManageSystemPort | None = getattr(request.app.state, "management", None)
        query = management.list_events if management is not None else v3.events.execute
        result = query(
            admin,
            source_id=_text(q.get("source_id"), "source_id"),
            submission_id=_text(q.get("submission_id"), "submission_id"),
            block_id=None if block in (None, "") else _int(block, "block_id", minimum=1),
            offset=_int(q.get("offset", "0"), "offset", minimum=0),
            limit=_int(q.get("limit", "50"), "limit", minimum=1, maximum=100),
        )
    except AuditUnauthorized:
        return _json({"error": "unauthorized"}, 401)
    except (AuditForbidden, PermissionError):
        return _json({"error": "forbidden"}, 403)
    except AuditRequestInvalid as exc:
        return _invalid(exc.code, exc.detail)
    return _json(result)


def parse_audit_body(body: Any) -> AuditRequest:
    if not isinstance(body, dict):
        raise AuditRequestInvalid("invalid_body", "oggetto JSON atteso")
    unknown = set(body) - {"selection", "first", "last", "scope", "mode"}
    if unknown:
        raise AuditRequestInvalid("unknown_field", f"campi non ammessi: {', '.join(sorted(unknown))}")
    selection = body.get("selection")
    if not isinstance(selection, list):
        raise AuditRequestInvalid("invalid_selection", "selection: lista di {block_id, position}")
    refs = []
    for item in selection:
        if not isinstance(item, dict) or set(item) != {"block_id", "position"}:
            raise AuditRequestInvalid("invalid_selection", "selection: lista di {block_id, position}")
        refs.append(EventRef(_int(item["block_id"], "block_id", minimum=1),
                             _int(item["position"], "position", minimum=0)))
    first = body.get("first", 1)
    last = body.get("last")
    scope = body.get("scope", "local")
    mode = body.get("mode", "ordinary")
    if not isinstance(scope, str) or not isinstance(mode, str):
        raise AuditRequestInvalid("invalid_scope", "scope e mode sono stringhe")
    return AuditRequest(
        selection=tuple(refs),
        first=_int(first if first is not None else 1, "first", minimum=1),
        last=None if last is None else _int(last, "last", minimum=1),
        scope=scope,  # type: ignore[arg-type]
        mode=mode,  # type: ignore[arg-type]
    )


@router.post("/api/v3/admin/audits", tags=TAGS)
async def create_audit(request: Request):
    v3, admin, error = _context(request, mutating=True)
    if error:
        return error
    raw = await request.body()
    if len(raw) > MAX_BODY_BYTES:
        return _invalid("body_too_large", f"al massimo {MAX_BODY_BYTES} byte")
    try:
        audit_request = parse_audit_body(json.loads(raw or b"null"))
    except json.JSONDecodeError:
        return _invalid("invalid_json", "body JSON non valido")
    except AuditRequestInvalid as exc:
        return _invalid(exc.code, exc.detail)
    try:
        report = v3.run_audit.execute(admin, audit_request)
    except AuditUnauthorized:
        return _json({"error": "unauthorized"}, 401)
    except AuditForbidden:
        return _json({"error": "forbidden"}, 403)
    except AuditRequestInvalid as exc:
        return _invalid(exc.code, exc.detail)
    except CycleBusy as exc:
        return _json({"error": "cycle_busy", "reason": busy_reason(exc)}, 409)
    except ReportNotSaved as exc:
        # Il rapporto esiste ma non è stato salvato: nessun report_id da aprire.
        return _json({"error": "report_not_saved", "report": exc.document}, 503)
    return _json({"report_id": report["report_id"], "report": report})
