"""Shared candle query helper serving Binance Parquet+REST and multi-asset venues."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import polars as pl
from fastapi import HTTPException, Request
from sqlalchemy.orm import Session, sessionmaker

from api.market_cache import (
    cached_load_candles,
    cached_rest_candles,
    merge_parquet_and_rest,
    resolve_instrument,
    serialize_candle_rows,
)
from api.multi_asset_market import infer_non_binance_route, load_multi_asset_candles
from quant_engine.data import fetch_rest_candles, validate_timeframe
from quant_engine.data.calendars import get_symbol_session_metadata


def query_candles_payload(
    request: Request,
    symbol: str,
    interval: str,
    *,
    limit: int | None = None,
    start_ms: int | None = None,
    end_ms: int | None = None,
    alpaca_feed: str = "iex",
) -> dict[str, Any]:
    """Resolve venue, merge Parquet cache with optional live REST gaps, and serialize candles."""
    try:
        tf = validate_timeframe(interval)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    factory: sessionmaker[Session] = request.app.state.session_factory
    data_dir: Path = request.app.state.config.data_dir
    with factory() as session:
        inst = resolve_instrument(session, symbol)
        non_bin = infer_non_binance_route(symbol, inst)
        if non_bin is not None:
            m_venue, m_sym, m_ac = non_bin
            df, feed_meta = load_multi_asset_candles(
                request,
                session,
                data_dir,
                venue=m_venue,
                venue_symbol=m_sym,
                asset_class=m_ac,
                interval=tf,
                limit=limit,
                start_ms=start_ms,
                end_ms=end_ms,
                alpaca_feed=alpaca_feed,
            )
            if limit is not None and limit > 0 and df.height > limit:
                df = df.tail(limit)
            candles = serialize_candle_rows(df)
            if candles and (end_ms is None or request.app.state.ws_hub.latest_tick(symbol) is None):
                last_px = float(candles[-1]["close"])
                if last_px > 0:
                    request.app.state.ws_hub.publish_tick(
                        symbol, last_px, last_px, int(datetime.now(tz=UTC).timestamp() * 1000)
                    )
            session_meta = get_symbol_session_metadata(
                symbol,
                asset_class=m_ac,
                venue=m_venue,
                delayed_minutes=int(feed_meta.get("delayedMinutes") or 0),
                has_live_stream=bool(feed_meta.get("hasLiveStream", False)),
            )
            return {
                "candles": candles,
                "metadata": {
                    "isPartial": False,
                    "backfillQueued": False,
                    "historicalCoverageStart": candles[0]["time"] if candles else None,
                    "session": session_meta,
                    **feed_meta,
                },
            }

        upper = symbol.strip().upper()
        if inst is not None:
            venue, venue_symbol = inst.venue, inst.venue_symbol
        elif upper.endswith("USDT"):
            venue, venue_symbol = "binance_futures", upper
        else:
            venue = "binance_spot"
            venue_symbol = f"{upper}T" if upper.endswith("USD") else upper

    start_ts = datetime.fromtimestamp(start_ms / 1000.0, tz=UTC) if start_ms is not None else None
    end_ts = datetime.fromtimestamp(end_ms / 1000.0, tz=UTC) if end_ms is not None else None

    df = cached_load_candles(data_dir, venue_symbol, interval=tf, venue=venue)
    first_parquet_ms = int(df.head(1).item(0, "ts").timestamp() * 1000) if not df.is_empty() else 0
    last_parquet_ms = int(df.tail(1).item(0, "ts").timestamp() * 1000) if not df.is_empty() else 0
    if start_ts is not None:
        df = df.filter(pl.col("ts") >= start_ts)
    if end_ts is not None:
        df = df.filter(pl.col("ts") <= end_ts)

    if request.app.state.config.enable_upstream_rest and venue in (
        "binance_spot",
        "binance_futures",
    ):
        is_ranged = start_ms is not None and end_ms is not None
        need_left = first_parquet_ms > 0 and (
            (start_ms is not None and start_ms < first_parquet_ms)
            or (
                start_ms is None
                and end_ms is not None
                and end_ms <= last_parquet_ms
                and limit is not None
                and df.height < limit
            )
        )
        if need_left and (end_ms is None or end_ms >= first_parquet_ms):
            try:
                left_end_ms = first_parquet_ms - 1
                left_limit = (
                    limit
                    if is_ranged
                    else (max(limit - df.height, 10) if limit is not None else 1000)
                )
                left_key = (venue, venue_symbol.upper(), tf, left_limit, start_ms, left_end_ms)
                left_df = cached_rest_candles(
                    left_key,
                    60.0 if is_ranged else 15.0,
                    lambda: fetch_rest_candles(
                        venue_symbol,
                        interval=tf,
                        venue=venue,
                        limit=left_limit,
                        start_ms=start_ms,
                        end_ms=left_end_ms,
                    ),
                )
                df = merge_parquet_and_rest(
                    df,
                    left_df,
                    interval=tf,
                    last_parquet_ms=last_parquet_ms,
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
            except Exception:
                pass

        needs_rest = df.is_empty() or (end_ms is None) or (end_ms > last_parquet_ms)
        if needs_rest:
            try:
                req_limit = limit if is_ranged else (limit or 1000)
                ttl = 60.0 if is_ranged else 15.0
                cache_key = (venue, venue_symbol.upper(), tf, req_limit, start_ms, end_ms)
                rest_df = cached_rest_candles(
                    cache_key,
                    ttl,
                    lambda: fetch_rest_candles(
                        venue_symbol,
                        interval=tf,
                        venue=venue,
                        limit=req_limit,
                        start_ms=start_ms,
                        end_ms=end_ms,
                    ),
                )
                df = merge_parquet_and_rest(
                    df,
                    rest_df,
                    interval=tf,
                    last_parquet_ms=last_parquet_ms,
                    start_ms=start_ms,
                    end_ms=end_ms,
                )
            except Exception:
                pass
    if limit is not None and limit > 0 and df.height > limit:
        df = df.tail(limit)

    candles = serialize_candle_rows(df)
    coverage_start = candles[0]["time"] if candles else None
    session_meta = get_symbol_session_metadata(
        symbol, asset_class="crypto", venue=venue, delayed_minutes=0, has_live_stream=True
    )
    return {
        "candles": candles,
        "metadata": {
            "isPartial": False,
            "backfillQueued": False,
            "historicalCoverageStart": coverage_start,
            "provider": venue,
            "feedLabel": "Binance Live",
            "delayedMinutes": 0,
            "hasLiveStream": True,
            "session": session_meta,
        },
    }
