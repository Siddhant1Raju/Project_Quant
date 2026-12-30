"""Venue naming and account-model mapping between Project Quant and NautilusTrader."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

PHASE4A_EQUITY_VENUES: frozenset[str] = frozenset({"alpaca_stocks", "yahoo"})
PHASE4B_FUTURES_VENUES: frozenset[str] = frozenset({"cme", "comex", "nymex"})
SUPPORTED_BACKTEST_VENUES: frozenset[str] = frozenset(
    {"binance_spot", "binance_futures", "alpaca_stocks", "yahoo", "cme", "comex", "nymex"}
)
PHASE1_SUPPORTED_VENUES: frozenset[str] = SUPPORTED_BACKTEST_VENUES

_REPO_TO_NT_VENUE: dict[str, str] = {
    "binance_spot": "BINANCE",
    "binance_futures": "BINANCE",
    "alpaca_stocks": "ALPACA",
    "yahoo": "YAHOO",
    "cme": "CME",
    "comex": "COMEX",
    "nymex": "NYMEX",
    "dukascopy": "DUKASCOPY",
    "custom_upload": "CUSTOM",
    "mt5": "MT5",
}

_VENUE_DEFAULT_QUOTE: dict[str, str] = {
    "binance_spot": "USDT",
    "binance_futures": "USDT",
    "alpaca_stocks": "USD",
    "yahoo": "USD",
    "cme": "USD",
    "comex": "USD",
    "nymex": "USD",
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
    """Return True when the venue uses perpetual/margin accounting (Binance USD-M)."""
    return venue.strip().lower() == "binance_futures"


def is_dated_futures_venue(venue: str) -> bool:
    """Return True when the venue uses dated FuturesContract MARGIN accounting."""
    return venue.strip().lower() in PHASE4B_FUTURES_VENUES


def is_equity_venue(venue: str) -> bool:
    """Return True when the venue uses single-currency CASH Equity instruments."""
    return venue.strip().lower() in PHASE4A_EQUITY_VENUES


def assert_phase1_venue_supported(venue: str) -> None:
    """Fail fast for venues not yet wired into Nautilus backtesting."""
    key = venue.strip().lower()
    if key not in SUPPORTED_BACKTEST_VENUES:
        raise ValueError(
            f"engine=nautilus unsupported venue '{venue}' "
            f"(supported: {', '.join(sorted(SUPPORTED_BACKTEST_VENUES))})"
        )


def quote_currency_for_payload(payload: Mapping[str, Any]) -> str:
    """Resolve account/quote currency from payload or venue default (never hardcoded globally)."""
    raw = payload.get("quote_asset")
    if isinstance(raw, str) and raw.strip():
        return raw.strip().upper()
    venue = str(payload.get("venue", "")).strip().lower()
    symbol = str(payload.get("venue_symbol", "")).strip().upper()
    if venue == "yahoo" and (symbol.endswith(".NS") or symbol.endswith(".BO")):
        return "INR"
    return _VENUE_DEFAULT_QUOTE.get(venue, "USDT")


def assert_yahoo_equity_asset_class(venue: str, asset_class: str | None) -> None:
    """Reject non-equity yahoo symbols (forex/cfd) until Phase 4B/FX routing is implemented."""
    if venue.strip().lower() != "yahoo":
        return
    if asset_class is not None and asset_class.strip().lower() not in (
        "equities",
        "equity",
        "stock",
    ):
        raise ValueError(
            f"engine=nautilus does not yet support yahoo asset_class '{asset_class}' "
            "(only 'equities' in Phase 4A)"
        )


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
