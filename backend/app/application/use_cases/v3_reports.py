"""Read-only report consultation independent of HTTP and Ethereum clients."""
from collections.abc import Callable
from copy import deepcopy
from typing import Any

from app.application.ports.v3 import ExchangeRateProvider, ReportStore
from app.domain.networks import SEPOLIA_CHAIN_ID
from app.domain.v2 import Admin

SEPOLIA_ETHERSCAN_BASE = "https://sepolia.etherscan.io"
DEFAULT_PAGE_LIMIT = 20
MAX_PAGE_LIMIT = 100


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
        rate_provider: ExchangeRateProvider | None = None,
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
