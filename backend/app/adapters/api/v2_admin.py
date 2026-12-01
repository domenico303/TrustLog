"""Minimal V2 administrative console: login, logout, block status, verification, recovery.

Session: random opaque token in an ``HttpOnly`` + ``SameSite=Strict`` cookie (plus
``Secure`` with HTTPS); the database stores only SHA-256(token). CSRF: a form token
derived from the session (HMAC-SHA256 keyed with the session token) on every
authenticated POST; the login form uses a double-submit cookie. Every consultation,
verification and recovery route is protected server-side. Page text is in Italian
for the team's demo; codes in JSON responses are in English.
"""

from __future__ import annotations

import hashlib
import hmac
import secrets
from datetime import UTC
from html import escape

from fastapi import APIRouter, Form, Request
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from app.adapters.api.v2_context import V2Components, get_v2
from app.application.use_cases.v2_admin_auth import InvalidCredentials, LoginThrottled
from app.application.use_cases.v2_integrity import (
    BlockNotFound,
    BlockOverview,
    BlockVerification,
)
from app.domain.v2 import Admin

SESSION_COOKIE = "trustlog_session"
LOGIN_CSRF_COOKIE = "trustlog_login_csrf"
CSRF_HEADER = "x-csrf-token"
RECOVER_RESULTS = {
    "idle", "confirmed", "pending", "retry", "suspended", "stale", "unavailable", "error",
}


def csrf_for(session_token: str) -> str:
    key = session_token.encode("ascii")
    return hmac.new(key, b"trustlog-csrf-v1", hashlib.sha256).hexdigest()


def _same(a: str | None, b: str | None) -> bool:
    return bool(a) and bool(b) and hmac.compare_digest(a.encode(), b.encode())


# ------------------------------------------------------------------------------- HTML

_CSS = """body{font:15px/1.45 system-ui,sans-serif;margin:2rem auto;max-width:72rem;padding:0 1rem;color:#1d232a}
h1{font-size:1.4rem}table{border-collapse:collapse;width:100%;margin:1rem 0}
th,td{border-bottom:1px solid #d5dae0;padding:.4rem .5rem;text-align:left;vertical-align:top}
th{background:#f3f5f7}.ok{color:#17663a;font-weight:600}.ko{color:#a3201b;font-weight:600}
.muted{color:#5c6670}code{font-size:.85em;word-break:break-all}form.inline{display:inline}
label{display:block;margin:.6rem 0 .2rem}input{padding:.4rem;width:18rem}
button{padding:.35rem .8rem;margin-top:.6rem}.err{color:#a3201b}
header{display:flex;justify-content:space-between;align-items:center}"""


def _page(title: str, body: str, status: int = 200) -> HTMLResponse:
    html = (f"<!doctype html><html lang=it><head><meta charset=utf-8>"
            f"<meta name=viewport content='width=device-width,initial-scale=1'>"
            f"<title>{escape(title)} · TrustLog</title><style>{_CSS}</style></head>"
            f"<body>{body}</body></html>")
    return HTMLResponse(html, status_code=status)


def _login_page(csrf: str, error: str | None = None, status: int = 200) -> HTMLResponse:
    message = f"<p class=err role=alert>{escape(error)}</p>" if error else ""
    return _page("Accesso", f"""<h1>TrustLog · accesso amministrativo</h1>{message}
<form method=post action=/auth/login>
<input type=hidden name=csrf value="{escape(csrf)}">
<label for=login>Login</label><input id=login name=login autocomplete=username required>
<label for=password>Password</label>
<input id=password name=password type=password autocomplete=current-password required>
<div><button type=submit>Accedi</button></div></form>""", status)


def _level_cell(ok: bool, reason: str) -> str:
    return f"<span class={'ok' if ok else 'ko'}>{'OK' if ok else 'ANOMALIA'}</span>" + (
        "" if ok else f"<br><span class=muted>{escape(reason)}</span>")


_ONCHAIN_LABEL = {"match": "coincide", "absent": "assente", "mismatch": "DIVERSO",
                  "unavailable": "rete non disponibile", "not_checked": "non verificato"}


def _overview_rows(rows: list[BlockOverview]) -> str:
    if not rows:
        return "<tr><td colspan=8 class=muted>Nessun blocco V2 registrato.</td></tr>"
    out = []
    for row in rows:
        v, a = row.verification, row.anchor
        anchor = escape(a.status) if a else "<span class=muted>n/d</span>"
        if a and a.reason and a.status not in ("confirmed",):
            anchor += f"<br><span class=muted>{escape(a.reason)}</span>"
        tx = (
            f"<code>{escape(a.tx_hash)}</code>" if a and a.tx_hash
            else "<span class=muted>—</span>"
        )
        out.append(
            f"<tr><td><a href=/admin/blocks/{v.block_id}>{v.block_id}</a></td>"
            f"<td>{escape(v.source_id)}<br><span class=muted>{escape(v.submission_id)}</span></td>"
            f"<td>{v.event_count}</td><td>{_level_cell(v.l1.ok, v.l1.reason)}</td>"
            f"<td>{_level_cell(v.l2.ok, v.l2.reason)}</td><td>{anchor}</td><td>{tx}</td>"
            f"<td>{escape(_ONCHAIN_LABEL[row.onchain])}</td></tr>")
    return "".join(out)


def _admin_page(
    admin: Admin, csrf: str, rows: list[BlockOverview], recent, notice: str
) -> HTMLResponse:
    trail = "".join(
        f"<tr><td>{escape(e.at.astimezone(UTC).strftime('%Y-%m-%d %H:%M:%S'))}Z</td>"
        f"<td>{escape(e.actor)}</td><td>{escape(e.action)}</td><td>{escape(e.target)}</td>"
        f"<td>{escape(e.outcome)}</td><td class=muted>{escape(e.detail)}</td></tr>"
        for e in recent[:20]) or "<tr><td colspan=6 class=muted>—</td></tr>"
    note = f"<p role=status>{escape(notice)}</p>" if notice else ""
    return _page("Stato", f"""<header><h1>TrustLog · stato dei blocchi</h1>
<form class=inline method=post action=/auth/logout><input type=hidden name=csrf value="{escape(csrf)}">
<span class=muted>{escape(admin.login)}</span> <button type=submit>Esci</button></form></header>{note}
<p class=muted>L1: integrità dei singoli record. L2: ordine, struttura, collegamento e firma del blocco.
Verifiche rieseguite sul materiale persistito a ogni apertura della pagina.</p>
<table><thead><tr><th>Blocco</th><th>Sorgente / invio</th><th>Eventi</th><th>L1</th><th>L2</th>
<th>Ancoraggio</th><th>tx_hash</th><th>Valore on-chain</th></tr></thead>
<tbody>{_overview_rows(rows)}</tbody></table>
<form method=post action=/admin/recover><input type=hidden name=csrf value="{escape(csrf)}">
<button type=submit>Avvia recupero / riconciliazione</button></form>
<h2>Operazioni registrate</h2><table><thead><tr><th>Quando</th><th>Chi</th><th>Azione</th>
<th>Oggetto</th><th>Esito</th><th>Dettaglio</th></tr></thead><tbody>{trail}</tbody></table>""")


def _block_page(v: BlockVerification, records) -> HTMLResponse:
    rows = "".join(
        f"<tr><td>{r.position}</td><td>{escape(r.event_id)}</td>"
        f"<td>{escape(r.timestamp.astimezone(UTC).isoformat(timespec='microseconds'))}</td>"
        f"<td>{escape(r.admin_id)}</td><td>{escape(r.action_type)}</td>"
        f"<td><code>{r.digest.hex()}</code></td></tr>" for r in records)
    return _page(f"Blocco {v.block_id}", f"""<p><a href=/admin>&larr; stato</a></p>
<h1>Blocco {v.block_id}</h1>
<p>Sorgente <b>{escape(v.source_id)}</b>, invio <b>{escape(v.submission_id)}</b>,
{v.event_count} eventi.<br>block_hash <code>{v.block_hash.hex()}</code></p>
<p>L1: {_level_cell(v.l1.ok, v.l1.reason)} &nbsp; L2: {_level_cell(v.l2.ok, v.l2.reason)}</p>
<table><thead><tr><th>Posizione</th><th>event_id</th><th>timestamp (UTC)</th>
<th>admin_id dichiarato</th><th>action_type</th><th>digest</th></tr></thead><tbody>{rows}</tbody></table>""")


# ------------------------------------------------------------------------------- JSON

def verification_json(v: BlockVerification) -> dict:
    def level(r):
        return {"level": r.level, "target": r.target, "ok": r.ok, "reason": r.reason,
                "issues": [{"code": i.code, "position": i.position} for i in r.issues]}
    return {"block_id": v.block_id, "source_id": v.source_id, "submission_id": v.submission_id,
            "event_count": v.event_count, "block_hash": v.block_hash.hex(), "ok": v.ok,
            "levels": [level(v.l1), level(v.l2)]}


def overview_json(row: BlockOverview) -> dict:
    a = row.anchor
    return {**verification_json(row.verification), "onchain": row.onchain,
            "anchor": None if a is None else {"status": a.status, "tx_hash": a.tx_hash,
                                              "attempts": a.attempts, "reason": a.reason}}


# ------------------------------------------------------------------------------- router

router = APIRouter()

_NOT_CONFIGURED = {"error": "service_not_configured"}


def _session(v2: V2Components, request: Request) -> tuple[Admin, str] | None:
    token = request.cookies.get(SESSION_COOKIE)
    admin = v2.auth.resolve(token)
    return (admin, token) if admin and token else None


def _client(request: Request) -> str:
    return request.client.host if request.client else "unknown"


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=303)


def _set_login_csrf(v2: V2Components, response: Response, value: str) -> None:
    response.set_cookie(
        LOGIN_CSRF_COOKIE, value, max_age=900, httponly=True, samesite="strict",
        secure=v2.cookies.secure, path="/",
    )


def _unconfigured_page() -> HTMLResponse:
    return _page("Non disponibile", "<p>Servizio V2 non configurato.</p>", 503)


@router.get("/login", response_class=HTMLResponse, include_in_schema=False)
def login_form(request: Request):
    v2 = get_v2(request)
    if v2 is None:
        return _unconfigured_page()
    if _session(v2, request):
        return RedirectResponse("/admin", status_code=303)
    csrf = secrets.token_urlsafe(32)
    response = _login_page(csrf)
    _set_login_csrf(v2, response, csrf)
    return response


@router.post("/auth/login", include_in_schema=False)
def login(
    request: Request,
    login: str = Form(""),
    password: str = Form(""),
    csrf: str = Form(""),
):
    v2 = get_v2(request)
    if v2 is None:
        return _unconfigured_page()
    if not _same(request.cookies.get(LOGIN_CSRF_COOKIE), csrf):
        fresh = secrets.token_urlsafe(32)
        response = _login_page(fresh, "Sessione del modulo scaduta: riprova.", 403)
        _set_login_csrf(v2, response, fresh)
        return response
    try:
        grant = v2.auth.login(
            login, password, _client(request),
            previous_token=request.cookies.get(SESSION_COOKIE),
        )
    except LoginThrottled as exc:
        response = _login_page(csrf, "Troppi tentativi. Riprova più tardi.", 429)
        response.headers["Retry-After"] = str(exc.retry_after)
        return response
    except InvalidCredentials:
        return _login_page(csrf, "Credenziali non valide.", 401)
    response = RedirectResponse("/admin", status_code=303)
    response.delete_cookie(LOGIN_CSRF_COOKIE, path="/")
    # Expiry is enforced server-side (resolve_session); the cookie lasts at most as long.
    response.set_cookie(
        SESSION_COOKIE, grant.token, max_age=v2.cookies.max_age, httponly=True,
        samesite="strict", secure=v2.cookies.secure, path="/",
    )
    return response


@router.post("/auth/logout", include_in_schema=False)
def logout(request: Request, csrf: str = Form("")):
    v2 = get_v2(request)
    if v2 is None:
        return _unconfigured_page()
    current = _session(v2, request)
    if current is None:
        return _to_login()
    admin, token = current
    if not _same(csrf_for(token), csrf):
        return JSONResponse({"error": "csrf"}, status_code=403)
    v2.auth.logout(token, admin.login)
    response = _to_login()
    response.delete_cookie(SESSION_COOKIE, path="/")
    return response


@router.get("/admin", response_class=HTMLResponse, include_in_schema=False)
def admin_page(request: Request, recover: str = ""):
    v2 = get_v2(request)
    if v2 is None:
        return _unconfigured_page()
    current = _session(v2, request)
    if current is None:
        return _to_login()
    admin, token = current
    rows = v2.console.overview(admin.login)
    notice = f"Recupero eseguito: {recover}." if recover in RECOVER_RESULTS else ""
    return _admin_page(admin, csrf_for(token), rows, v2.audit.recent(), notice)


@router.get("/admin/blocks/{block_id}", response_class=HTMLResponse, include_in_schema=False)
def block_page(request: Request, block_id: int):
    v2 = get_v2(request)
    if v2 is None:
        return _unconfigured_page()
    current = _session(v2, request)
    if current is None:
        return _to_login()
    try:
        verification = v2.console.verify.verify_block(block_id, current[0].login)
        records = v2.console.verify.load(block_id).records
    except BlockNotFound:
        return _page("Non trovato", "<p>Blocco inesistente. <a href=/admin>Stato</a></p>", 404)
    return _block_page(verification, records)


@router.post("/admin/recover", include_in_schema=False)
def recover_form(request: Request, csrf: str = Form("")):
    v2 = get_v2(request)
    if v2 is None:
        return _unconfigured_page()
    current = _session(v2, request)
    if current is None:
        return _to_login()
    admin, token = current
    if not _same(csrf_for(token), csrf):
        return JSONResponse({"error": "csrf"}, status_code=403)
    try:
        result = v2.console.recover(admin.login)
    except Exception:
        result = "error"
    return RedirectResponse(f"/admin?recover={result}", status_code=303)


# --- JSON for scripts and tests; POSTs require the X-CSRF-Token header ---------------

def _api_session(request: Request, mutating: bool):
    v2 = get_v2(request)
    if v2 is None:
        return None, None, JSONResponse(_NOT_CONFIGURED, status_code=503)
    current = _session(v2, request)
    if current is None:
        return None, None, JSONResponse({"error": "unauthorized"}, status_code=401)
    if mutating and not _same(csrf_for(current[1]), request.headers.get(CSRF_HEADER)):
        return None, None, JSONResponse({"error": "csrf"}, status_code=403)
    return v2, current[0], None


@router.get("/api/v2/admin/session", tags=["Administration (V2)"])
def api_session(request: Request):
    v2, admin, error = _api_session(request, mutating=False)
    if error:
        return error
    token = request.cookies[SESSION_COOKIE]
    return {"login": admin.login, "csrf_token": csrf_for(token)}


@router.get("/api/v2/admin/blocks", tags=["Administration (V2)"])
def api_blocks(request: Request):
    v2, admin, error = _api_session(request, mutating=False)
    if error:
        return error
    return {"blocks": [overview_json(r) for r in v2.console.overview(admin.login)]}


@router.post("/api/v2/admin/blocks/{block_id}/verify", tags=["Administration (V2)"])
def api_verify(request: Request, block_id: int):
    v2, admin, error = _api_session(request, mutating=True)
    if error:
        return error
    try:
        return verification_json(v2.console.verify.verify_block(block_id, admin.login))
    except BlockNotFound:
        return JSONResponse({"error": "block_not_found"}, status_code=404)


@router.post("/api/v2/admin/recover", tags=["Administration (V2)"])
def api_recover(request: Request):
    v2, admin, error = _api_session(request, mutating=True)
    if error:
        return error
    return {"result": v2.console.recover(admin.login)}
