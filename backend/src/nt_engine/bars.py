"""Polars Parquet lake DataFrame -> NautilusTrader Bar conversion."""

from __future__ import annotations

import math
from decimal import Decimal

import polars as pl
from nautilus_trader.model.data import Bar, BarSpecification, BarType
from nautilus_trader.model.enums import AggregationSource, BarAggregation, PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Price, Quantity

from nt_engine.timeframes import interval_to_nt_spec, timeframe_ns


def make_bar_type(
    instrument_id: InstrumentId,
    step: int,
    aggregation: BarAggregation,
) -> BarType:
    """Build an EXTERNAL LAST BarType matching Project Quant OHLCV bars."""
    spec = BarSpecification(step, aggregation, PriceType.LAST)
    return BarType(instrument_id, spec, AggregationSource.EXTERNAL)


def df_to_nautilus_bars(
    df: pl.DataFrame,
    instrument_id: InstrumentId,
    step: int,
    aggregation: BarAggregation,
    price_prec: int,
    size_prec: int,
) -> list[Bar]:
    """Convert open-timestamped lake candles to Nautilus Bars with exact instrument precisions.

    Sets ``ts_event`` to bar open (ns) and ``ts_init`` to bar close (open + interval_ns).
    """
    if df.is_empty():
        return []

    bar_type = make_bar_type(instrument_id, step, aggregation)
    interval_ns = timeframe_ns(step, aggregation)
    sorted_df = df.sort("ts")
    if sorted_df.get_column("ts").n_unique() != sorted_df.height:
        raise ValueError(f"Duplicate candle timestamps detected for {instrument_id}")
    ts_ns = sorted_df.get_column("ts").dt.epoch("ns").to_list()

    bars: list[Bar] = []
    for i, row in enumerate(sorted_df.iter_rows(named=True)):
        ts_event = int(ts_ns[i])
        ts_init = ts_event + interval_ns
        raw_vol = row["volume"]
        vol_dec = (
            Decimal(str(raw_vol))
            if (raw_vol is not None and math.isfinite(float(raw_vol)) and float(raw_vol) >= 0.0)
            else Decimal("0")
        )
        bars.append(
            Bar(
                bar_type,
                Price(Decimal(str(row["open"])), price_prec),
                Price(Decimal(str(row["high"])), price_prec),
                Price(Decimal(str(row["low"])), price_prec),
                Price(Decimal(str(row["close"])), price_prec),
                Quantity(vol_dec, size_prec),
                ts_event,
                ts_init,
            )
        )
    return bars


def df_to_nautilus_bars_for_interval(
    df: pl.DataFrame,
    instrument_id: InstrumentId,
    interval: str,
    price_prec: int,
    size_prec: int,
) -> tuple[BarType, list[Bar]]:
    """Convenience helper converting a DataFrame using a repo interval string."""
    step, aggregation = interval_to_nt_spec(interval)
    bar_type = make_bar_type(instrument_id, step, aggregation)
    bars = df_to_nautilus_bars(df, instrument_id, step, aggregation, price_prec, size_prec)
    return bar_type, bars
