"""V3 Reports HTTP adapter and read-only consultation service (feature/blockchain-v3).

Exposes:
* ``GET /api/v3/admin/reports`` — paginated persistent audit history with optional
  ``block_id`` filter, sorted by ``checked_at`` DESC, ``report_id`` DESC.
* ``GET /api/v3/admin/reports/{report_id}`` — single persisted audit report or 404.
* ``GET /api/v3/admin/blocks`` — paginated block summary (supports
  ``anchor_status=confirmed``), including confirmed blocks with no audit yet.

Read-only guarantees:
* Never performs Ethereum RPC calls and never triggers the anchor worker.
* Authorization is enforced both at the HTTP layer (V2 admin session cookie) and
  inside ``ReportConsultationService`` so direct use-case calls are also protected.
"""

from __future__ import annotations

from collections.abc import Callable
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime
import json
import threading
import time
from typing import Any
from urllib.request import Request as UrlRequest, urlopen

from fastapi import APIRouter, FastAPI, Query, Request
from fastapi.responses import JSONResponse

from app.adapters.api.v2_admin import SESSION_COOKIE
from app.adapters.api.v2_context import get_v2
from app.adapters.blockchain.sepolia import SEPOLIA_CHAIN_ID
from app.application.ports.v3 import ReportStore
from app.domain.v2 import Admin

SEPOLIA_ETHERSCAN_BASE = "https://sepolia.etherscan.io"
DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100
FALLBACK_ETH_EUR_RATE = 2760.50
RATE_CACHE_TTL_SECONDS = 300.0
RATE_HTTP_TIMEOUT_SECONDS = 2.0


def _fetch_coinbase_eth_eur(timeout: float = RATE_HTTP_TIMEOUT_SECONDS) -> float:
    req = UrlRequest(
        "https://api.coinbase.com/v2/prices/ETH-EUR/spot",
        headers={"Accept": "application/json", "User-Agent": "TrustLog/0.3"},
    )
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    rate = float(payload["data"]["amount"])
    if rate <= 0:
        raise ValueError("non-positive ETH/EUR rate")
    return rate


def _fetch_coingecko_eth_eur(timeout: float = RATE_HTTP_TIMEOUT_SECONDS) -> float:
    req = UrlRequest(
        "https://api.coingecko.com/api/v3/simple/price?ids=ethereum&vs_currencies=eur",
        headers={"Accept": "application/json", "User-Agent": "TrustLog/0.3"},
    )
    with urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    rate = float(payload["ethereum"]["eur"])
    if rate <= 0:
        raise ValueError("non-positive ETH/EUR rate")
    return rate


class CachedEthEurRateProvider:
    """Fetches live ETH/EUR spot price with in-memory TTL cache and offline fallback."""

    def __init__(
        self,
        *,
        ttl_seconds: float = RATE_CACHE_TTL_SECONDS,
        timeout_seconds: float = RATE_HTTP_TIMEOUT_SECONDS,
        fallback_rate: float = FALLBACK_ETH_EUR_RATE,
        fetchers: tuple[tuple[str, Callable[[float], float]], ...] | None = None,
    ) -> None:
        self._ttl = ttl_seconds
        self._timeout = timeout_seconds
        self._fallback = fallback_rate
        self._fetchers = fetchers or (
            ("Coinbase", _fetch_coinbase_eth_eur),
            ("CoinGecko", _fetch_coingecko_eth_eur),
        )
        self._lock = threading.Lock()
        self._cached: dict[str, Any] | None = None
        self._cached_at: float = 0.0

    def __call__(self) -> dict[str, Any]:
        now = time.monotonic()
        with self._lock:
            if self._cached is not None and (now - self._cached_at) < self._ttl:
                return dict(self._cached)

        fresh: dict[str, Any] | None = None
        for source_name, fn in self._fetchers:
            try:
                rate = round(float(fn(self._timeout)), 2)
                if rate > 0:
                    fresh = {
                        "rate": rate,
                        "source": source_name,
                        "fetched_at": datetime.now(UTC).isoformat().replace("+00:00", "Z"),
                    }
                    break
            except Exception:
                continue

        with self._lock:
            if fresh is not None:
                self._cached = fresh
                self._cached_at = time.monotonic()
                return dict(fresh)
            if self._cached is not None:
                return dict(self._cached)
            fallback = {
                "rate": self._fallback,
                "source": "fallback",
                "fetched_at": None,
            }
            self._cached = fallback
            self._cached_at = time.monotonic()
            return dict(fallback)


class UnauthorizedAdminError(PermissionError):
    """Caller is not an authenticated active TrustLog administrator."""


class ReportNotFoundError(LookupError):
    """Requested report_id does not exist in ReportStore."""


def _explorer_tx_url(tx_hash: str | None, chain_id: int | None = SEPOLIA_CHAIN_ID) -> str | None:
    if not tx_hash or chain_id != SEPOLIA_CHAIN_ID:
        return None
    normalized = tx_hash if tx_hash.startswith("0x") else f"0x{tx_hash}"
    return f"{SEPOLIA_ETHERSCAN_BASE}/tx/{normalized}"


def _explorer_contract_url(
    contract: str | None, chain_id: int | None = SEPOLIA_CHAIN_ID
) -> str | None:
    if not contract or chain_id != SEPOLIA_CHAIN_ID:
        return None
    if not contract.startswith("0x") or len(contract) != 42:
        return None
    return f"{SEPOLIA_ETHERSCAN_BASE}/address/{contract}"


def _report_sort_key(report: dict[str, Any]) -> tuple[str, str]:
    return (str(report.get("checked_at") or ""), str(report.get("report_id") or ""))


def _report_matches_block(report: dict[str, Any], block_id: int) -> bool:
    coverage = report.get("coverage") or {}
    for field in ("expected_ids", "examined_ids", "missing_ids", "unchecked_ids"):
        ids = coverage.get(field) or []
        if block_id in ids:
            return True
    for item in report.get("selection") or []:
        if isinstance(item, dict) and item.get("block_id") == block_id:
            return True
    for finding in report.get("findings") or []:
        if isinstance(finding, dict) and finding.get("block_id") == block_id:
            return True
    rng = report.get("range") or {}
    first = rng.get("first")
    last = rng.get("last")
    if isinstance(first, int) and isinstance(last, int) and first <= block_id <= last:
        return True
    return False


class InMemoryReportStore:
    """In-memory implementation of ``app.application.ports.v3.ReportStore`` for isolated tests."""

    def __init__(self, initial: list[dict[str, Any]] | None = None) -> None:
        self._reports: dict[str, dict[str, Any]] = {}
        for item in initial or []:
            self.save(item)

    def save(self, report: dict) -> None:
        report_id = str(report.get("report_id") or "").strip()
        if not report_id:
            raise ValueError("report_id is required")
        self._reports[report_id] = deepcopy(report)

    def get(self, report_id: str) -> dict | None:
        doc = self._reports.get(report_id)
        return deepcopy(doc) if doc is not None else None

    def recent(
        self, *, block_id: int | None, offset: int, limit: int
    ) -> tuple[list[dict], int]:
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if limit < 1 or limit > MAX_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_LIMIT}")
        rows = list(self._reports.values())
        if block_id is not None:
            rows = [r for r in rows if _report_matches_block(r, block_id)]
        rows.sort(key=_report_sort_key, reverse=True)
        total = len(rows)
        page = [deepcopy(r) for r in rows[offset : offset + limit]]
        return page, total


def _enrich_report_view(report: dict[str, Any]) -> dict[str, Any]:
    doc = deepcopy(report)
    chain_view = doc.get("chain_view")
    if isinstance(chain_view, dict):
        chain_id = chain_view.get("chain_id")
        contract = chain_view.get("contract")
        url = _explorer_contract_url(contract, chain_id)
        if url and "explorer_url" not in chain_view:
            chain_view["explorer_url"] = url
    return doc


class ReportConsultationService:
    """Use-case service for reading persisted audit reports and confirmed blocks.

    Strictly read-only: never contacts Sepolia RPC or the anchor worker.
    """

    def __init__(
        self,
        report_store: ReportStore,
        list_blocks: Callable[..., Any],
        *,
        default_chain_id: int = SEPOLIA_CHAIN_ID,
        rate_provider: Callable[[], dict[str, Any]] | None = None,
    ) -> None:
        self._reports = report_store
        self._list_blocks = list_blocks
        self._default_chain_id = default_chain_id
        self._rate_provider = rate_provider

    @staticmethod
    def _require_active_admin(admin: Admin | None) -> Admin:
        if admin is None or not getattr(admin, "active", False):
            raise UnauthorizedAdminError("active TrustLog administrator required")
        return admin

    @staticmethod
    def _validate_pagination(offset: int, limit: int) -> None:
        if offset < 0:
            raise ValueError("offset must be >= 0")
        if limit < 1 or limit > MAX_PAGE_LIMIT:
            raise ValueError(f"limit must be between 1 and {MAX_PAGE_LIMIT}")

    def list_reports(
        self,
        admin: Admin | None,
        *,
        block_id: int | None = None,
        offset: int = 0,
        limit: int = DEFAULT_PAGE_LIMIT,
    ) -> dict[str, Any]:
        self._require_active_admin(admin)
        self._validate_pagination(offset, limit)
        if block_id is not None and block_id < 1:
            raise ValueError("block_id must be >= 1")

        items, total = self._reports.recent(block_id=block_id, offset=offset, limit=limit)
        ordered = sorted(
            (_enrich_report_view(item) for item in items),
            key=_report_sort_key,
            reverse=True,
        )
        return {
            "items": ordered,
            "total": int(total),
            "offset": offset,
            "limit": limit,
        }

    def get_report(self, admin: Admin | None, report_id: str) -> dict[str, Any]:
        self._require_active_admin(admin)
        cleaned = (report_id or "").strip()
        if not cleaned:
            raise ReportNotFoundError("empty report_id")
        doc = self._reports.get(cleaned)
        if doc is None:
            raise ReportNotFoundError(cleaned)
        return _enrich_report_view(doc)

    def _query_blocks(
        self,
        *,
        anchor_status: str | None,
        source_id: str | None,
        first: int | None,
        last: int | None,
        offset: int,
        limit: int,
    ) -> tuple[list[dict[str, Any]], int]:
        """Support both the database `list_blocks(...)` signature and status-aware providers."""
        try:
            raw = self._list_blocks(
                anchor_status=anchor_status,
                source_id=source_id,
                first=first,
                last=last,
                offset=offset,
                limit=limit,
            )
        except TypeError:
            # Compatibility with `v3_audit.list_blocks(source_id=..., first=..., last=..., offset=..., limit=...)`
            raw_list = list(
                self._list_blocks(
                    source_id=source_id,
                    first=first,
                    last=last,
                    offset=0,
                    limit=MAX_PAGE_LIMIT,
                )
            )
            if anchor_status is not None:
                raw_list = [
                    b for b in raw_list if b.get("anchor_status") == anchor_status
                ]
            raw_list.sort(key=lambda b: int(b["block_id"]))
            return raw_list[offset : offset + limit], len(raw_list)

        if isinstance(raw, tuple) and len(raw) == 2:
            rows, total = raw
            return list(rows), int(total)
        rows = list(raw)
        if anchor_status is not None:
            rows = [b for b in rows if b.get("anchor_status") == anchor_status]
        return rows, len(rows)

    def list_blocks(
        self,
        admin: Admin | None,
        *,
        anchor_status: str | None = None,
        source_id: str | None = None,
        first: int | None = None,
        last: int | None = None,
        offset: int = 0,
        limit: int = DEFAULT_PAGE_LIMIT,
    ) -> dict[str, Any]:
        self._require_active_admin(admin)
        self._validate_pagination(offset, limit)
        if first is not None and first < 1:
            raise ValueError("first must be >= 1")
        if last is not None and last < 1:
            raise ValueError("last must be >= 1")
        if first is not None and last is not None and last < first:
            raise ValueError("last must be >= first")

        rows, total = self._query_blocks(
            anchor_status=anchor_status,
            source_id=source_id,
            first=first,
            last=last,
            offset=offset,
            limit=limit,
        )

        enriched: list[dict[str, Any]] = []
        for row in rows:
            item = deepcopy(row)
            block_id = int(item["block_id"])
            recent_reports, _ = self._reports.recent(
                block_id=block_id, offset=0, limit=1
            )
            if recent_reports:
                latest = recent_reports[0]
                item["last_audit"] = {
                    "report_id": latest.get("report_id"),
                    "checked_at": latest.get("checked_at"),
                    "scope": latest.get("scope"),
                    "levels": latest.get("levels"),
                }
            else:
                item["last_audit"] = None

            tx_hash = item.get("tx_hash")
            chain_id = item.get("chain_id", self._default_chain_id)
            explorer_url = _explorer_tx_url(tx_hash, chain_id)
            if explorer_url and "explorer_url" not in item:
                item["explorer_url"] = explorer_url
            enriched.append(item)

        result: dict[str, Any] = {
            "items": enriched,
            "total": total,
            "offset": offset,
            "limit": limit,
        }
        if self._rate_provider is not None:
            result["eth_eur"] = self._rate_provider()
        return result


@dataclass(frozen=True)
class V3ReportsContext:
    service: ReportConsultationService
    resolve_admin: Callable[[Request], Admin | None] | None = None


def _resolve_admin(request: Request, ctx: V3ReportsContext) -> Admin | None:
    if ctx.resolve_admin is not None:
        return ctx.resolve_admin(request)
    v2 = get_v2(request)
    if v2 is None:
        return None
    token = request.cookies.get(SESSION_COOKIE)
    return v2.auth.resolve(token)


def _get_reports_context(request: Request) -> V3ReportsContext | None:
    return getattr(request.app.state, "v3_reports", None)


def _authenticate(request: Request) -> tuple[V3ReportsContext | None, Admin | None, JSONResponse | None]:
    ctx = _get_reports_context(request)
    if ctx is None:
        return None, None, JSONResponse({"error": "service_not_configured"}, status_code=503)
    admin = _resolve_admin(request, ctx)
    if admin is None:
        return None, None, JSONResponse({"error": "unauthorized"}, status_code=401)
    if not admin.active:
        return None, None, JSONResponse({"error": "forbidden"}, status_code=403)
    return ctx, admin, None


router = APIRouter(tags=["Reports (V3)"])


@router.get("/api/v3/admin/reports")
def api_list_reports(
    request: Request,
    block_id: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
):
    ctx, admin, error = _authenticate(request)
    if error is not None:
        return error
    assert ctx is not None and admin is not None
    try:
        return ctx.service.list_reports(
            admin, block_id=block_id, offset=offset, limit=limit
        )
    except UnauthorizedAdminError:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": "invalid_query", "detail": str(exc)}, status_code=422)


@router.get("/api/v3/admin/reports/{report_id}")
def api_get_report(request: Request, report_id: str):
    ctx, admin, error = _authenticate(request)
    if error is not None:
        return error
    assert ctx is not None and admin is not None
    try:
        return ctx.service.get_report(admin, report_id)
    except UnauthorizedAdminError:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    except ReportNotFoundError:
        return JSONResponse({"error": "report_not_found"}, status_code=404)


@router.get("/api/v3/admin/blocks")
def api_list_blocks(
    request: Request,
    anchor_status: str | None = Query(default=None),
    source_id: str | None = Query(default=None),
    first: int | None = Query(default=None, ge=1),
    last: int | None = Query(default=None, ge=1),
    offset: int = Query(default=0, ge=0),
    limit: int = Query(default=DEFAULT_PAGE_LIMIT, ge=1, le=MAX_PAGE_LIMIT),
):
    ctx, admin, error = _authenticate(request)
    if error is not None:
        return error
    assert ctx is not None and admin is not None
    try:
        return ctx.service.list_blocks(
            admin,
            anchor_status=anchor_status,
            source_id=source_id,
            first=first,
            last=last,
            offset=offset,
            limit=limit,
        )
    except UnauthorizedAdminError:
        return JSONResponse({"error": "forbidden"}, status_code=403)
    except ValueError as exc:
        return JSONResponse({"error": "invalid_query", "detail": str(exc)}, status_code=422)


def create_reports_test_app(
    report_store: ReportStore,
    list_blocks: Callable[..., Any],
    *,
    resolve_admin: Callable[[Request], Admin | None],
) -> FastAPI:
    """Build an isolated FastAPI app exposing only the V3 Reports router for branch tests."""
    app = FastAPI(title="TrustLog V3 Reports (isolated test app)")
    service = ReportConsultationService(report_store, list_blocks)
    app.state.v3_reports = V3ReportsContext(service=service, resolve_admin=resolve_admin)
    app.include_router(router)
    return app
