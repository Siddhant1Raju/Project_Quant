"""Unit tests for Polars -> NautilusTrader Bar conversion and timeframe mapping."""

from __future__ import annotations

from datetime import UTC, datetime

import polars as pl
import pytest
from nautilus_trader.model.enums import BarAggregation
from nautilus_trader.model.identifiers import InstrumentId

from nt_engine.bars import df_to_nautilus_bars, df_to_nautilus_bars_for_interval
from nt_engine.timeframes import interval_to_nt_spec, timeframe_ns


def test_interval_mapping_and_invalid() -> None:
    assert interval_to_nt_spec("1m") == (1, BarAggregation.MINUTE)
    assert interval_to_nt_spec("1h") == (1, BarAggregation.HOUR)
    assert interval_to_nt_spec("4h") == (4, BarAggregation.HOUR)
    assert interval_to_nt_spec("1d") == (1, BarAggregation.DAY)
    assert interval_to_nt_spec("1w") == (1, BarAggregation.WEEK)
    assert timeframe_ns(1, BarAggregation.HOUR) == 3_600_000_000_000

    with pytest.raises(ValueError, match="Unsupported Nautilus interval"):
        interval_to_nt_spec("2h")


def test_df_to_nautilus_bars_timestamps_and_precisions() -> None:
    df = pl.DataFrame(
        {
            "ts": [
                datetime(2025, 1, 1, 1, 0, tzinfo=UTC),
                datetime(2025, 1, 1, 0, 0, tzinfo=UTC),
            ],
            "open": [101.1234, 100.5678],
            "high": [105.0, 102.0],
            "low": [99.0, 98.5],
            "close": [103.25, 101.12],
            "volume": [12.34567, 5.1],
            "quote_volume": [1200.0, 500.0],
            "trade_count": [100, 50],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))

    inst_id = InstrumentId.from_str("BTCUSDT.BINANCE")
    bars = df_to_nautilus_bars(
        df,
        inst_id,
        1,
        BarAggregation.HOUR,
        price_prec=2,
        size_prec=4,
    )
    assert len(bars) == 2
    # Sorted ascending by ts_event (bar OPEN) with ts_init = bar CLOSE.
    assert bars[0].ts_event < bars[1].ts_event
    assert bars[0].ts_init - bars[0].ts_event == 3_600_000_000_000
    assert bars[0].open.precision == 2
    assert bars[0].volume.precision == 4
    assert str(bars[0].open) == "100.57"
    assert str(bars[0].volume) == "5.1000"

    bt, conv_bars = df_to_nautilus_bars_for_interval(df, inst_id, "1h", price_prec=2, size_prec=4)
    assert bt.spec.step == 1
    assert bt.spec.aggregation == BarAggregation.HOUR
    assert len(conv_bars) == 2


def test_df_to_nautilus_bars_empty() -> None:
    empty = pl.DataFrame(
        schema={
            "ts": pl.Datetime("ms", "UTC"),
            "open": pl.Float64,
            "high": pl.Float64,
            "low": pl.Float64,
            "close": pl.Float64,
            "volume": pl.Float64,
        }
    )
    bars = df_to_nautilus_bars(
        empty,
        InstrumentId.from_str("BTCUSDT.BINANCE"),
        1,
        BarAggregation.HOUR,
        price_prec=2,
        size_prec=3,
    )
    assert bars == []


def test_df_to_nautilus_bars_sanitizes_nan_volume() -> None:
    df = pl.DataFrame(
        {
            "ts": [datetime(2025, 1, 1, 0, 0, tzinfo=UTC)],
            "open": [100.0],
            "high": [101.0],
            "low": [99.0],
            "close": [100.5],
            "volume": [float("nan")],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    bars = df_to_nautilus_bars(
        df, InstrumentId.from_str("AAPL.ALPACA"), 1, BarAggregation.DAY, price_prec=2, size_prec=0
    )
    assert len(bars) == 1
    assert bars[0].volume.as_decimal() == 0
