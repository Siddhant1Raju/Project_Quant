"""Venue naming and account-model mapping between Project Quant and NautilusTrader."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

PHASE1_SUPPORTED_VENUES: frozenset[str] = frozenset({"binance_spot", "binance_futures"})

_REPO_TO_NT_VENUE: dict[str, str] = {
    "binance_spot": "BINANCE",
    "binance_futures": "BINANCE",
    "alpaca_stocks": "ALPACA",
    "yahoo": "YAHOO",
    "dukascopy": "DUKASCOPY",
    "custom_upload": "CUSTOM",
    "mt5": "MT5",
}

_VENUE_DEFAULT_QUOTE: dict[str, str] = {
    "binance_spot": "USDT",
    "binance_futures": "USDT",
    "alpaca_stocks": "USD",
    "yahoo": "USD",
    "dukascopy": "USD",
    "custom_upload": "USD",
    "mt5": "USD",
}


def venue_to_nt(venue: str) -> str:
    """Map a Project Quant venue constant to its Nautilus Venue string."""
    key = venue.strip().lower()
    if key not in _REPO_TO_NT_VENUE:
        raise ValueError(f"Unknown venue '{venue}' for Nautilus mapping")
    return _REPO_TO_NT_VENUE[key]


def is_futures_venue(venue: str) -> bool:
    """Return True when the venue uses perpetual/margin accounting."""
    return venue.strip().lower() == "binance_futures"


def assert_phase1_venue_supported(venue: str) -> None:
    """Fail fast for venues deferred to Phase 4 multi-asset work."""
    key = venue.strip().lower()
    if key not in PHASE1_SUPPORTED_VENUES:
        raise ValueError(
            f"engine=nautilus unsupported venue '{venue}' in Phase 1 "
            f"(supported: {', '.join(sorted(PHASE1_SUPPORTED_VENUES))})"
        )


def quote_currency_for_payload(payload: Mapping[str, Any]) -> str:
    """Resolve account/quote currency from payload or venue default (never hardcoded globally)."""
    raw = payload.get("quote_asset")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    venue = str(payload.get("venue", "")).strip().lower()
    return _VENUE_DEFAULT_QUOTE.get(venue, "USDT")


def base_asset_for_payload(payload: Mapping[str, Any]) -> str:
    """Resolve base asset code from payload or strip the quote suffix from venue_symbol."""
    raw = payload.get("base_asset")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    symbol = str(payload.get("venue_symbol", "")).strip().upper()
    quote = quote_currency_for_payload(payload)
    if symbol.endswith(quote) and len(symbol) > len(quote):
        return symbol[: -len(quote)]
    return symbol
