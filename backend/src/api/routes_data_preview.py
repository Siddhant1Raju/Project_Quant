"""Shared constants and raw local Parquet preview payload builder."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl
from fastapi import HTTPException

from quant_engine.data import (
    VENUE_BINANCE_SPOT,
    VENUE_CUSTOM_UPLOAD,
    VENUE_DUKASCOPY,
    VENUE_YAHOO,
    load_candles,
    validate_timeframe,
    validate_venue_symbol,
)
from quant_engine.data.contracts import VENUE_ALPACA_STOCKS

SOURCE_LABELS: dict[str, str] = {
    VENUE_BINANCE_SPOT: "Binance Vision",
    VENUE_YAHOO: "Yahoo Finance",
    VENUE_CUSTOM_UPLOAD: "Custom Upload",
    VENUE_ALPACA_STOCKS: "Alpaca Stocks",
    VENUE_DUKASCOPY: "Dukascopy FX",
    "mt5": "MetaTrader 5",
    "binance_futures": "Binance Futures",
}
ACTIVE_STATUSES = frozenset({"ready", "partial"})


def _parse_sec(val: int, name: str) -> datetime:
    if val < 0:
        raise HTTPException(status_code=400, detail=f"{name} must be non-negative")
    try:
        return datetime.fromtimestamp(int(val), tz=UTC)
    except (OverflowError, OSError, ValueError) as exc:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid {name} (expected Unix epoch seconds, not milliseconds)",
        ) from exc


def preview_local_dataset_payload(
    data_dir: Path,
    venue: str,
    venue_symbol: str,
    *,
    interval: str = "1d",
    limit: int = 500,
    before_ts: int | None = None,
    after_ts: int | None = None,
) -> dict[str, Any]:
    """Return raw local Parquet candles (before_ts/after_ts/time UTC sec; first/last in ms)."""
    if venue not in SOURCE_LABELS:
        raise HTTPException(status_code=400, detail=f"Unsupported venue '{venue}'")
    try:
        sym = validate_venue_symbol(venue_symbol, venue=venue)
        tf = validate_timeframe(interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if before_ts is not None and after_ts is not None:
        raise HTTPException(
            status_code=400, detail="Provide either before_ts or after_ts, not both"
        )

    before_dt = _parse_sec(before_ts, "before_ts") if before_ts is not None else None
    after_dt = _parse_sec(after_ts, "after_ts") if after_ts is not None else None

    capped = max(50, min(int(limit), 2000))
    raw_df = load_candles(data_dir, sym, interval=tf, venue=venue, cleaned=False)
    if raw_df.is_empty():
        return {
            "venue": venue,
            "venue_symbol": sym,
            "interval": tf,
            "total_bars": 0,
            "returned_bars": 0,
            "skipped_invalid": 0,
            "has_more": False,
            "has_newer": False,
            "first_ts": None,
            "last_ts": None,
            "candles": [],
        }

    df = (
        raw_df.drop_nulls(subset=["ts", "open", "high", "low", "close"])
        .filter(
            pl.col("open").is_finite()
            & pl.col("high").is_finite()
            & pl.col("low").is_finite()
            & pl.col("close").is_finite()
        )
        .unique(subset=["ts"], keep="last")
        .sort("ts")
    )
    skipped_invalid = int(raw_df.height - df.height)
    if df.is_empty():
        return {
            "venue": venue,
            "venue_symbol": sym,
            "interval": tf,
            "total_bars": 0,
            "returned_bars": 0,
            "skipped_invalid": skipped_invalid,
            "has_more": False,
            "has_newer": False,
            "first_ts": None,
            "last_ts": None,
            "candles": [],
        }

    total_bars = int(df.height)
    ts_col = df.get_column("ts")
    first_dt = ts_col.item(0)
    last_dt = ts_col.item(-1)
    first_ts = int(first_dt.timestamp() * 1000) if isinstance(first_dt, datetime) else None
    last_ts = int(last_dt.timestamp() * 1000) if isinstance(last_dt, datetime) else None

    ts_dtype = df.schema["ts"]
    if after_dt is not None:
        window_df = df.filter(pl.col("ts") > pl.lit(after_dt).cast(ts_dtype))
        page_df = window_df.head(capped)
        has_more = int(df.height - window_df.height) > 0
        has_newer = int(window_df.height) > int(page_df.height)
    elif before_dt is not None:
        window_df = df.filter(pl.col("ts") < pl.lit(before_dt).cast(ts_dtype))
        page_df = window_df.tail(capped)
        has_more = int(window_df.height) > int(page_df.height)
        has_newer = int(df.height - window_df.height) > 0
    else:
        page_df = df.tail(capped)
        has_more = int(df.height) > int(page_df.height)
        has_newer = False

    candles_by_sec: dict[int, dict[str, Any]] = {}
    for row in page_df.to_dicts():
        t_sec = int(row["ts"].timestamp())
        vol_raw = row.get("volume")
        vol = float(vol_raw) if vol_raw is not None and vol_raw == vol_raw else 0.0
        candles_by_sec[t_sec] = {
            "time": t_sec,
            "open": float(row["open"]),
            "high": float(row["high"]),
            "low": float(row["low"]),
            "close": float(row["close"]),
            "volume": vol if abs(vol) != float("inf") else 0.0,
        }
    candles = [candles_by_sec[k] for k in sorted(candles_by_sec)]
    return {
        "venue": venue,
        "venue_symbol": sym,
        "interval": tf,
        "total_bars": total_bars,
        "returned_bars": len(candles),
        "skipped_invalid": skipped_invalid,
        "has_more": has_more,
        "has_newer": has_newer,
        "first_ts": first_ts,
        "last_ts": last_ts,
        "candles": candles,
    }
