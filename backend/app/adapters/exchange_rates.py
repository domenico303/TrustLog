"""Outbound spot-rate adapter with TTL cache and offline fallback."""
import json
import threading
import time
from collections.abc import Callable
from datetime import UTC, datetime
from typing import Any
from urllib.request import Request as UrlRequest, urlopen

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
