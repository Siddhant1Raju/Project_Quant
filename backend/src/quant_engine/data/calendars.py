"""Market session calendars for America/New_York equities, Forex (17:00 ET), and 24/7 crypto."""

from __future__ import annotations

from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from quant_engine.data.calendars_holidays import _easter_sunday as _easter_sunday
from quant_engine.data.calendars_holidays import _last_weekday as _last_weekday
from quant_engine.data.calendars_holidays import _nth_weekday as _nth_weekday
from quant_engine.data.calendars_holidays import _observed as _observed
from quant_engine.data.calendars_holidays import is_nse_trading_day as is_nse_trading_day
from quant_engine.data.calendars_holidays import is_nyse_trading_day as is_nyse_trading_day
from quant_engine.data.calendars_holidays import nse_holidays as nse_holidays
from quant_engine.data.calendars_holidays import nyse_early_closes as nyse_early_closes
from quant_engine.data.calendars_holidays import nyse_holidays as nyse_holidays

NY_TZ = ZoneInfo("America/New_York")
IST_TZ = ZoneInfo("Asia/Kolkata")

EQUITY_OPEN_ET = time(9, 30)
EQUITY_CLOSE_ET = time(16, 0)
EQUITY_EARLY_CLOSE_ET = time(13, 0)
NSE_OPEN_IST = time(9, 15)
NSE_CLOSE_IST = time(15, 30)
FOREX_ROLLOVER_ET = time(17, 0)

_FX_CODES = ("EUR", "USD", "GBP", "JPY", "CHF", "AUD", "NZD", "CAD", "INR", "SGD", "CNH")


def annualization_days(asset_class: str) -> float:
    """Return annualization period factor for daily Sharpe & covariance by asset class."""
    ac = asset_class.strip().lower()
    if ac in ("equities", "equity", "stock", "stocks", "etf"):
        return 252.0
    if ac in ("forex", "fx", "cfd", "commodity", "commodities", "futures"):
        return 260.0
    return 365.0


def resolve_exchange_profile(symbol: str = "", asset_class: str = "crypto", venue: str = "") -> str:
    """Resolve exchange session profile: nse | nyse | forex | crypto."""
    sym = symbol.strip().upper()
    v = venue.strip().lower()
    ac = asset_class.strip().lower()
    if sym.endswith((".NS", ".BO")):
        return "nse"
    base_fx = sym.removesuffix("=X")
    is_fx_pair = len(base_fx) == 6 and base_fx[:3] in _FX_CODES and base_fx[3:] in _FX_CODES
    if ac in ("forex", "fx") or v == "mt5" or sym.endswith("=X") or is_fx_pair:
        return "forex"
    if (
        ac in ("equities", "equity", "stock", "stocks", "etf", "cfd")
        or v in ("alpaca_stocks", "yahoo")
        or sym.endswith("=F")
        or sym.startswith("^")
    ):
        return "nyse"
    return "crypto"


def is_market_open(
    ts: datetime, asset_class: str = "crypto", symbol: str = "", venue: str = ""
) -> bool:
    """Return True if regular trading session is open at `ts` for the symbol/asset class."""
    profile = resolve_exchange_profile(symbol, asset_class=asset_class, venue=venue)
    if profile == "crypto":
        return True
    utc_dt = ts.astimezone(UTC) if ts.tzinfo else ts.replace(tzinfo=UTC)
    if profile == "nse":
        ist_dt = utc_dt.astimezone(IST_TZ)
        if not is_nse_trading_day(ist_dt.date()):
            return False
        return NSE_OPEN_IST <= ist_dt.time() < NSE_CLOSE_IST
    ny_dt = utc_dt.astimezone(NY_TZ)
    d = ny_dt.date()
    t = ny_dt.time()
    if profile == "nyse":
        if not is_nyse_trading_day(d):
            return False
        close_t = EQUITY_EARLY_CLOSE_ET if d in nyse_early_closes(d.year) else EQUITY_CLOSE_ET
        return EQUITY_OPEN_ET <= t < close_t
    if profile == "forex":
        if d in (date(d.year, 12, 25), date(d.year, 1, 1)):
            return False
        wd = ny_dt.weekday()  # Mon=0 .. Sun=6
        if wd == 5:  # Saturday closed all day
            return False
        if wd == 6:  # Sunday opens 17:00 ET
            return t >= FOREX_ROLLOVER_ET
        if wd == 4:  # Friday closes 17:00 ET
            return t < FOREX_ROLLOVER_ET
        return True
    return True


def get_symbol_session_metadata(
    symbol: str,
    asset_class: str = "crypto",
    venue: str = "",
    *,
    delayed_minutes: int = 0,
    has_live_stream: bool = False,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Return structured session clock metadata for chart header & candle countdown."""
    cur = now.astimezone(UTC) if now and now.tzinfo else (now or datetime.now(tz=UTC))
    delay = max(0, int(delayed_minutes))
    effective_cur = cur - timedelta(minutes=delay)
    profile = resolve_exchange_profile(symbol, asset_class=asset_class, venue=venue)
    meta_map = {
        "nse": ("NSE", "Asia/Kolkata", "09:15", "15:30"),
        "nyse": ("US Equities", "America/New_York", "09:30", "16:00"),
        "forex": ("Forex", "America/New_York", "17:00", "17:00"),
        "crypto": ("Crypto", "UTC", "00:00", "24:00"),
    }
    ex_label, tz_name, open_str, close_str = meta_map[profile]
    return {
        "exchange": profile,
        "exchangeLabel": "BSE" if symbol.strip().upper().endswith(".BO") else ex_label,
        "timezone": tz_name,
        "openTime": open_str,
        "closeTime": close_str,
        "marketOpen": is_market_open(
            effective_cur, asset_class=asset_class, symbol=symbol, venue=venue
        ),
        "realMarketOpen": is_market_open(cur, asset_class=asset_class, symbol=symbol, venue=venue),
        "delayedMinutes": delay,
        "hasLiveStream": has_live_stream,
    }


def trading_session_date(
    ts: datetime, asset_class: str = "crypto", *, is_daily: bool = False
) -> str:
    """Map an observation timestamp to its canonical YYYY-MM-DD market close session date."""
    utc_dt = ts.astimezone(UTC) if ts.tzinfo else ts.replace(tzinfo=UTC)
    ac = asset_class.strip().lower()
    if ac == "crypto" or is_daily:
        return utc_dt.date().isoformat()
    if (
        utc_dt.hour == 0
        and utc_dt.minute == 0
        and utc_dt.second == 0
        and ac
        not in (
            "equities",
            "equity",
            "stock",
            "stocks",
            "etf",
            "forex",
            "fx",
            "cfd",
        )
    ):
        return utc_dt.date().isoformat()
    ny_dt = utc_dt.astimezone(NY_TZ)
    if ac in ("forex", "fx", "cfd"):
        # Forex day rolls at 17:00 ET: Sunday 18:00 ET belongs to Monday's trade date.
        session_d = (
            ny_dt.date() + timedelta(days=1) if ny_dt.time() >= FOREX_ROLLOVER_ET else ny_dt.date()
        )
        if session_d.weekday() == 5:
            session_d += timedelta(days=2)
        elif session_d.weekday() == 6:
            session_d += timedelta(days=1)
        return session_d.isoformat()
    return ny_dt.date().isoformat()


_INTERVAL_MS: dict[str, int] = {
    "1m": 60_000,
    "5m": 300_000,
    "15m": 900_000,
    "30m": 1_800_000,
    "1h": 3_600_000,
    "4h": 14_400_000,
    "1d": 86_400_000,
    "1w": 604_800_000,
}


def count_missing_session_gaps(
    ts_ms: list[int],
    *,
    profile: str = "crypto",
    interval: str = "1m",
) -> int:
    """Count missing bars strictly inside open market sessions (avoids weekend/holiday noise)."""
    step_ms = _INTERVAL_MS.get(interval)
    if step_ms is None or len(ts_ms) < 2:
        return 0
    if profile == "crypto":
        gaps = 0
        for prev_t, cur_t in zip(ts_ms, ts_ms[1:], strict=False):
            diff = cur_t - prev_t
            if diff > step_ms:
                gaps += (diff // step_ms) - 1
        return gaps

    ac = "forex" if profile == "forex" else "equities"
    sym = ".NS" if profile == "nse" else ""
    gaps = 0
    for prev_t, cur_t in zip(ts_ms, ts_ms[1:], strict=False):
        diff = cur_t - prev_t
        if diff <= step_ms:
            continue
        if interval in ("1d", "1w"):
            if interval == "1w":
                if diff > step_ms:
                    gaps += (diff // step_ms) - 1
                continue
            d = datetime.fromtimestamp(prev_t / 1000.0, tz=UTC).date() + timedelta(days=1)
            end_d = datetime.fromtimestamp(cur_t / 1000.0, tz=UTC).date()
            while d < end_d:
                if profile == "nyse":
                    if is_nyse_trading_day(d):
                        gaps += 1
                elif profile == "nse":
                    if is_nse_trading_day(d):
                        gaps += 1
                elif d.weekday() < 5:
                    if not (profile == "forex" and d in (date(d.year, 12, 25), date(d.year, 1, 1))):
                        gaps += 1
                d += timedelta(days=1)
            continue

        # Intraday: cap expensive per-step scan at 10k steps per gap to stay O(reasonable)
        missing_slots = (diff // step_ms) - 1
        if missing_slots > 10_000:
            probe_t = prev_t + step_ms
            while probe_t < cur_t:
                dt = datetime.fromtimestamp(probe_t / 1000.0, tz=UTC)
                if is_market_open(dt, asset_class=ac, symbol=sym):
                    gaps += 1
                probe_t += max(step_ms, 3_600_000)
            continue
        probe_t = prev_t + step_ms
        while probe_t < cur_t:
            dt = datetime.fromtimestamp(probe_t / 1000.0, tz=UTC)
            if is_market_open(dt, asset_class=ac, symbol=sym):
                gaps += 1
            probe_t += step_ms
    return gaps


def session_status_summary(now: datetime | None = None) -> dict[str, Any]:
    """Return live open/closed session state & annualization table for UI/API."""
    cur = now.astimezone(UTC) if now and now.tzinfo else (now or datetime.now(tz=UTC))
    ny_now = cur.astimezone(NY_TZ)
    return {
        "utc_now": cur.isoformat(),
        "ny_now": ny_now.isoformat(),
        "markets": {
            "nse": {
                "timezone": "Asia/Kolkata",
                "session": "09:15-15:30 IST (Mon-Fri)",
                "open": is_market_open(cur, "equities", symbol=".NS"),
                "annualization_days": annualization_days("equities"),
            },
            "equities": {
                "timezone": "America/New_York",
                "session": "09:30-16:00 ET (Mon-Fri excl. NYSE holidays)",
                "open": is_market_open(cur, "equities"),
                "annualization_days": annualization_days("equities"),
            },
            "forex": {
                "timezone": "America/New_York",
                "session": "Sun 17:00 ET - Fri 17:00 ET",
                "open": is_market_open(cur, "forex"),
                "annualization_days": annualization_days("forex"),
            },
            "crypto": {
                "timezone": "UTC",
                "session": "24/7 Continuous",
                "open": True,
                "annualization_days": annualization_days("crypto"),
            },
        },
    }
