"""Key-free Yahoo Finance public market data client (India NSE/BSE, US Equities, Forex, Futures)."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx
import polars as pl

from quant_engine.data.calendars import is_market_open, resolve_exchange_profile
from quant_engine.data.contracts import (
    CANDLE_COLUMNS,
    empty_candles_df,
    validate_timeframe,
)
from quant_engine.data.resampler import resample_candles
from quant_engine.data.yahoo_cleaner import cleanup_yahoo_bars
from quant_engine.data.yahoo_http import (
    YAHOO_INTERVAL_MAP as _YAHOO_INTERVAL_MAP,
)
from quant_engine.data.yahoo_http import (
    infer_yahoo_asset_class as infer_yahoo_asset_class,
)
from quant_engine.data.yahoo_http import (
    is_fx_like_symbol as is_fx_like_symbol,
)
from quant_engine.data.yahoo_http import (
    normalize_yahoo_fx_symbol as normalize_yahoo_fx_symbol,
)
from quant_engine.data.yahoo_http import (
    yahoo_get_json as _yahoo_get_json,
)
from quant_engine.data.yahoo_http import (
    yahoo_search as yahoo_search,
)


@dataclass(frozen=True, slots=True)
class YahooChartResult:
    df: pl.DataFrame
    symbol: str
    exchange: str
    timezone: str
    asset_class: str
    delayed_minutes: int
    last_price: float | None
    depth_note: str | None
    source: str = "yahoo"


def fetch_yahoo_bars(
    symbol: str,
    *,
    interval: str = "1d",
    start_ms: int | None = None,
    end_ms: int | None = None,
    transport: httpx.BaseTransport | None = None,
) -> YahooChartResult:
    """Fetch real OHLCV candles from Yahoo Finance /v8/finance/chart with honest limits."""
    tf = validate_timeframe(interval)
    y_interval, max_days = _YAHOO_INTERVAL_MAP[tf]
    now = datetime.now(tz=UTC)
    depth_note: str | None = None

    eff_end = datetime.fromtimestamp(end_ms / 1000.0, tz=UTC) if end_ms else now
    if max_days is not None:
        safe_days = max(1, max_days - 1)
        floor_dt = now - timedelta(days=safe_days)
        if start_ms is not None and datetime.fromtimestamp(start_ms / 1000.0, tz=UTC) < floor_dt:
            depth_note = (
                f"Yahoo Finance {tf} history caps at ~{max_days} days; "
                "switch to 1h (2y), 1d (Max), or Alpaca for US stocks since 2016."
            )
        if eff_end <= floor_dt:
            return YahooChartResult(
                df=empty_candles_df(),
                symbol=symbol.strip().upper(),
                exchange="YAHOO",
                timezone="UTC",
                asset_class=infer_yahoo_asset_class(symbol),
                delayed_minutes=0,
                last_price=None,
                depth_note=depth_note,
            )
        default_span = min(safe_days, 6 if tf == "1m" else 59 if max_days == 60 else 120)
        eff_start = (
            max(floor_dt, datetime.fromtimestamp(start_ms / 1000.0, tz=UTC))
            if start_ms
            else max(floor_dt, eff_end - timedelta(days=default_span))
        )
    else:
        eff_start = (
            datetime.fromtimestamp(start_ms / 1000.0, tz=UTC)
            if start_ms
            else eff_end - timedelta(days=3650)
        )

    if eff_end <= eff_start:
        eff_start = eff_end - timedelta(days=5)

    p1 = int(eff_start.timestamp())
    p2 = int(eff_end.timestamp())
    query_sym = symbol.strip().upper()
    qs = (
        f"/v8/finance/chart/{query_sym}"
        f"?interval={y_interval}&period1={p1}&period2={p2}&includePrePost=false"
    )
    try:
        payload = _yahoo_get_json(qs, transport=transport)
    except ValueError:
        if max_days is not None and start_ms is not None:
            return YahooChartResult(
                df=empty_candles_df(),
                symbol=query_sym,
                exchange="YAHOO",
                timezone="UTC",
                asset_class=infer_yahoo_asset_class(query_sym),
                delayed_minutes=0,
                last_price=None,
                depth_note=depth_note,
            )
        raise
    res_list = payload.get("chart", {}).get("result") or []
    if not res_list:
        err = (payload.get("chart", {}).get("error") or {}).get("description") or "No Yahoo data"
        raise ValueError(str(err))

    res = res_list[0]
    meta = dict(res.get("meta") or {})
    quote = ((res.get("indicators") or {}).get("quote") or [{}])[0]
    timestamps = res.get("timestamp") or []
    opens = quote.get("open") or []
    highs = quote.get("high") or []
    lows = quote.get("low") or []
    closes = quote.get("close") or []
    vols = quote.get("volume") or []

    qt = str(meta.get("instrumentType") or "").upper()
    is_currency = qt == "CURRENCY" or query_sym.endswith("=X")
    is_daily = tf in ("1d", "1w")

    raw_rows: list[dict[str, Any]] = []
    for i, ts_sec in enumerate(timestamps):
        if (
            i >= len(opens)
            or opens[i] is None
            or highs[i] is None
            or lows[i] is None
            or closes[i] is None
        ):
            continue
        dt = datetime.fromtimestamp(int(ts_sec), tz=UTC)
        if is_daily:
            dt = dt.replace(hour=0, minute=0, second=0, microsecond=0)
        # Yahoo appends a 0-volume live-quote bar stamped "now" even when period2
        # is in the past — drop anything beyond the requested window.
        if dt > eff_end:
            continue
        vol = float(vols[i]) if i < len(vols) and vols[i] is not None else 0.0
        c_val = float(closes[i])
        raw_rows.append(
            {
                "ts": dt,
                "open": float(opens[i]),
                "high": float(highs[i]),
                "low": float(lows[i]),
                "close": c_val,
                "volume": vol,
                "quote_volume": vol * c_val,
                "trade_count": 0,
            }
        )

    cleaned = cleanup_yahoo_bars(raw_rows, is_daily=is_daily, is_currency=is_currency)
    asset_class = infer_yahoo_asset_class(query_sym, qt)
    ex_profile = resolve_exchange_profile(query_sym, asset_class=asset_class)
    if not cleaned:
        df = empty_candles_df()
    else:
        df = (
            pl.DataFrame(cleaned)
            .with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
            .select(list(CANDLE_COLUMNS))
            .unique(subset=["ts"], keep="last")
            .sort("ts")
        )
        if tf == "4h":
            df = resample_candles(df.lazy(), "4h", exchange_profile=ex_profile)

    raw_delay = int(meta.get("exchangeDataDelayedBy") or 0)
    if raw_delay <= 0 and ex_profile == "nse":
        raw_delay = 15
    elif raw_delay <= 0 and meta.get("regularMarketTime") is not None:
        if is_market_open(now, asset_class=asset_class, symbol=query_sym):
            lag_min = int((now.timestamp() - int(meta["regularMarketTime"])) // 60)
            if 3 <= lag_min <= 45:
                raw_delay = lag_min

    return YahooChartResult(
        df=df,
        symbol=str(meta.get("symbol") or query_sym),
        exchange=str(meta.get("fullExchangeName") or meta.get("exchangeName") or "YAHOO"),
        timezone=str(meta.get("exchangeTimezoneName") or "UTC"),
        asset_class=asset_class,
        delayed_minutes=max(0, raw_delay),
        last_price=float(meta["regularMarketPrice"])
        if meta.get("regularMarketPrice") is not None
        else None,
        depth_note=depth_note,
    )
