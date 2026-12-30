"""Yahoo Finance HTTP transport, symbol classification, and search helpers."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any

import httpx

from quant_engine.data.contracts import RateLimitExceededError
from quant_engine.data.yahoo_auth import YAHOO_HOSTS, YAHOO_UA, append_crumb, get_yahoo_auth

YAHOO_INTERVAL_MAP: dict[str, tuple[str, int | None]] = {
    "1m": ("1m", 7),
    "5m": ("5m", 60),
    "15m": ("15m", 60),
    "30m": ("30m", 60),
    "1h": ("60m", 730),
    "4h": ("60m", 730),
    "1d": ("1d", None),
    "1w": ("1wk", None),
}

_FX_CODES = ("EUR", "USD", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "INR", "SGD", "CNH")


def normalize_yahoo_fx_symbol(symbol: str) -> str:
    """Normalize plain 6-letter FX pairs (EURUSD -> EURUSD=X) while preserving .NS/=X/^ etc."""
    s = symbol.strip().upper()
    if len(s) == 6 and s[:3] in _FX_CODES and s[3:] in _FX_CODES and "=" not in s and "." not in s:
        return f"{s}=X"
    return s


def is_fx_like_symbol(symbol: str) -> bool:
    s = symbol.strip().upper().removesuffix("=X")
    return (len(s) == 6 and s[:3] in _FX_CODES and s[3:] in _FX_CODES) or symbol.upper().endswith(
        "=X"
    )


def infer_yahoo_asset_class(symbol: str, quote_type: str = "") -> str:
    qt = quote_type.strip().upper()
    upper = symbol.strip().upper()
    if qt == "CURRENCY" or upper.endswith("=X"):
        return "forex"
    if qt in ("FUTURE", "INDEX") or upper.endswith("=F") or upper.startswith("^"):
        return "cfd"
    return "equities"


def _parse_retry_after(headers: httpx.Headers) -> int:
    raw = headers.get("retry-after") or headers.get("x-ratelimit-reset")
    if raw and raw.strip().isdigit():
        val = int(raw.strip())
        if val > 1_000_000_000:
            return max(5, val - int(datetime.now(tz=UTC).timestamp()))
        return max(5, val)
    return 60


def yahoo_get_json(
    path_and_query: str, *, transport: httpx.BaseTransport | None = None
) -> dict[str, Any]:
    last_err: Exception = RuntimeError("Yahoo Finance request failed")
    headers = {"User-Agent": YAHOO_UA, "Accept": "application/json"}
    attempts = (0, 1) if transport is None else (0,)

    for attempt in attempts:
        cookies: dict[str, str] = {}
        req_path = path_and_query
        if transport is None:
            cookies, crumb = get_yahoo_auth(force_refresh=(attempt > 0))
            req_path = append_crumb(path_and_query, crumb)

        needs_auth_retry = False
        for host in YAHOO_HOSTS:
            try:
                with httpx.Client(
                    base_url=host,
                    headers=headers,
                    cookies=cookies or None,
                    timeout=12.0,
                    transport=transport,
                ) as c:
                    resp = c.get(req_path)
                if resp.status_code in (401, 403, 429):
                    if transport is None and attempt == 0:
                        needs_auth_retry = True
                        break
                    if resp.status_code == 429:
                        retry = _parse_retry_after(resp.headers)
                        raise RateLimitExceededError(
                            "yahoo",
                            retry_after_sec=retry,
                            message=f"Yahoo Finance rate limit hit — retry in {retry}s",
                        )
                    resp.raise_for_status()
                if resp.status_code in (400, 404, 422):
                    raise ValueError(
                        f"Yahoo Finance unavailable for {path_and_query}: HTTP {resp.status_code}"
                    )
                resp.raise_for_status()
                return dict(resp.json())
            except (RateLimitExceededError, ValueError):
                raise
            except httpx.HTTPError as exc:
                last_err = exc
        if not needs_auth_retry:
            break
    raise RuntimeError(f"Yahoo Finance unavailable across hosts: {last_err}")


def yahoo_search(
    query: str, *, limit: int = 20, transport: httpx.BaseTransport | None = None
) -> list[dict[str, Any]]:
    """Search Yahoo Finance public index (India .NS/.BO, US stocks, Forex =X, Futures =F)."""
    q = query.strip()
    if not q:
        return []
    query_param = httpx.QueryParams({"q": q})["q"]
    payload = yahoo_get_json(
        f"/v1/finance/search?q={query_param}&quotesCount={min(limit, 30)}&newsCount=0",
        transport=transport,
    )
    out: list[dict[str, Any]] = []
    for item in payload.get("quotes", []):
        sym = str(item.get("symbol") or "").strip()
        if not sym:
            continue
        qt = str(item.get("quoteType") or "").upper()
        if qt in ("CRYPTOCURRENCY", "OPTION"):
            continue
        asset_class = infer_yahoo_asset_class(sym, qt)
        out.append(
            {
                "symbol": sym,
                "displayName": str(item.get("shortname") or item.get("longname") or sym),
                "exchange": str(item.get("exchDisp") or item.get("exchange") or ""),
                "assetClass": asset_class,
                "quoteType": qt,
            }
        )
    return out
