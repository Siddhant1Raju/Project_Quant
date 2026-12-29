"""Tests for Phase 1.5 NautilusTrader perpetual FundingModule."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from decimal import Decimal

import polars as pl
import pytest

from nt_engine.funding import load_funding_schedule
from nt_engine.runner import run_nautilus_backtest_df


def _make_bars(count: int = 10, price: float = 1000.0) -> pl.DataFrame:
    start = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    ts = [start + timedelta(hours=i) for i in range(count)]
    return pl.DataFrame(
        {
            "ts": ts,
            "open": [price] * count,
            "high": [price + 5.0] * count,
            "low": [price - 5.0] * count,
            "close": [price] * count,
            "volume": [100.0] * count,
            "quote_volume": [100.0 * price] * count,
            "trade_count": [50] * count,
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


def _payload(script: str, **extra: object) -> dict[str, object]:
    p: dict[str, object] = {
        "run_id": "nt-funding-test",
        "script_id": "funding_probe",
        "source_code": script,
        "venue": "binance_futures",
        "venue_symbol": "BTCUSDT",
        "display_symbol": "BTCUSDT-PERP",
        "base_asset": "BTC",
        "quote_asset": "USDT",
        "interval": "1h",
        "tick_size": "0.01",
        "step_size": "0.001",
        "min_notional": "10.00",
        "taker_fee_bps": "0",
        "initial_cash": "10000",
        "params": {"pct_cash": "0.5", "leverage": 1},
    }
    p.update(extra)
    return p


_LONG_SCRIPT = """
import polars as pl
def generate_signals(df, params):
    n = df.height
    sig = [0] * n
    if n > 0:
        sig[0] = 1
    return df.select(pl.col("ts"), pl.Series("signal", sig, dtype=pl.Int8))
"""

_FLAT_SCRIPT = """
import polars as pl
def generate_signals(df, params):
    return df.select(pl.col("ts"), pl.Series("signal", [0] * df.height, dtype=pl.Int8))
"""


def test_load_funding_schedule_filters_window_and_uses_mark_fallback() -> None:
    t0 = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    funding_df = pl.DataFrame(
        {
            "ts": [
                t0 - timedelta(hours=8),
                t0 + timedelta(hours=2),
                t0 + timedelta(hours=4),
                t0 + timedelta(hours=12),
            ],
            "funding_rate": [0.001, 0.001, 0.0, 0.002],
            "mark_price": [999.0, 0.0, 1000.0, 1010.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    mark_df = pl.DataFrame(
        {
            "ts": [t0 + timedelta(hours=2)],
            "close": [1005.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))

    start_ns = int(t0.timestamp() * 1_000_000_000)
    end_ns = int((t0 + timedelta(hours=8)).timestamp() * 1_000_000_000)
    sched = load_funding_schedule(
        funding_df, mark_df=mark_df, start_ts_ns=start_ns, end_ts_ns=end_ns
    )
    assert len(sched) == 1
    assert sched[0].rate == Decimal("0.001")
    assert sched[0].mark_price == Decimal("1005.0")


def test_long_pays_positive_funding_exactly_once_and_flat_skips() -> None:
    bars = _make_bars(10, price=1000.0)
    t_fund = bars["ts"][5]
    funding_df = pl.DataFrame(
        {
            "ts": [t_fund],
            "funding_rate": [0.01],
            "mark_price": [1000.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))

    # Long 5.0 BTC @ 1000 (notional = $5000, fee=0). Funding rate +1% => pays -$50.00 once.
    res_long, _ = run_nautilus_backtest_df(bars, _payload(_LONG_SCRIPT), funding_df=funding_df)
    assert res_long.funding_model == "simulation_module"
    assert len(res_long.state.fills) == 1
    qty = res_long.state.fills[0].qty
    expected_final = Decimal("10000") - (qty * Decimal("1000") * Decimal("0.01"))
    assert Decimal(str(res_long.metrics.final_equity)) == expected_final

    # Without funding_df => funding_model == "none", final equity remains 10000.
    res_none, _ = run_nautilus_backtest_df(bars, _payload(_LONG_SCRIPT))
    assert res_none.funding_model == "none"
    assert Decimal(str(res_none.metrics.final_equity)) == Decimal("10000")

    # Flat account => funding skipped, final equity remains 10000.
    res_flat, _ = run_nautilus_backtest_df(bars, _payload(_FLAT_SCRIPT), funding_df=funding_df)
    assert res_flat.funding_model == "simulation_module"
    assert Decimal(str(res_flat.metrics.final_equity)) == Decimal("10000")


def test_short_receives_positive_funding_rate() -> None:
    # Build bars with a downward SMA cross so SmaCrossoverStrategy opens a short before funding.
    start = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    closes = [1000.0] * 10 + [900.0] * 10
    bars = pl.DataFrame(
        {
            "ts": [start + timedelta(hours=i) for i in range(len(closes))],
            "open": closes,
            "high": [c + 2.0 for c in closes],
            "low": [c - 2.0 for c in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
            "quote_volume": [100.0 * c for c in closes],
            "trade_count": [50] * len(closes),
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    funding_df = pl.DataFrame(
        {
            "ts": [bars["ts"][16]],
            "funding_rate": [0.01],
            "mark_price": [900.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))

    res, _ = run_nautilus_backtest_df(
        bars,
        _payload(
            "",
            script_id="sma_crossover",
            params={"fast": 2, "slow": 5, "pct_cash": "0.5", "leverage": 1, "allow_short": True},
        ),
        funding_df=funding_df,
    )
    assert res.funding_model == "simulation_module"
    assert len(res.state.fills) == 1
    assert res.state.fills[0].side == "SELL"
    qty = res.state.fills[0].qty
    expected_final = Decimal("10000") + (qty * Decimal("900") * Decimal("0.01"))
    assert Decimal(str(res.metrics.final_equity)) == expected_final


def test_funding_schedule_dedups_skips_null_ts_and_validates_columns() -> None:
    t0 = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    dup_df = pl.DataFrame(
        {
            "ts": [t0, t0, None],
            "funding_rate": [0.001, 0.002, 0.003],
            "mark_price": [1000.0, 1000.0, 1000.0],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    sched = load_funding_schedule(dup_df)
    assert len(sched) == 1
    assert sched[0].rate == Decimal("0.002")

    bad_df = pl.DataFrame({"ts": [t0], "mark_price": [1000.0]}).with_columns(
        pl.col("ts").cast(pl.Datetime("ms", "UTC"))
    )
    with pytest.raises(ValueError, match="missing required columns"):
        load_funding_schedule(bad_df)


def test_funding_boundary_does_not_charge_new_entry_and_charges_closed_position() -> None:
    bars = _make_bars(10, price=1000.0)
    # Boundary at bars[4].ts_init == bars[5].ts_event (05:00 UTC).
    t_bound = bars["ts"][5]
    funding_df = pl.DataFrame(
        {"ts": [t_bound], "funding_rate": [0.01], "mark_price": [1000.0]}
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))

    open_at_bound = """
import polars as pl
def generate_signals(df, params):
    n = df.height
    sig = [0] * n
    if n > 4:
        sig[4] = 1
    return df.select(pl.col("ts"), pl.Series("signal", sig, dtype=pl.Int8))
"""
    res_new, _ = run_nautilus_backtest_df(bars, _payload(open_at_bound), funding_df=funding_df)
    # Position opened at 05:00 (0s old) must NOT be charged 05:00 funding.
    assert Decimal(str(res_new.metrics.final_equity)) == Decimal("10000")

    close_at_bound = """
import polars as pl
def generate_signals(df, params):
    n = df.height
    sig = [0] * n
    if n > 0:
        sig[0] = 1
    if n > 4:
        sig[4] = -1
    return df.select(pl.col("ts"), pl.Series("signal", sig, dtype=pl.Int8))
"""
    res_close, strat_close = run_nautilus_backtest_df(
        bars, _payload(close_at_bound), funding_df=funding_df
    )
    qty = res_close.state.fills[0].qty
    expected = Decimal("10000") - (qty * Decimal("1000") * Decimal("0.01"))
    # Position held [01:00..05:00] and closed at 05:00 MUST pay 05:00 funding,
    # AND recorded_points[4] (04:00 bar closed at 05:00) reflects it immediately.
    assert Decimal(str(res_close.metrics.final_equity)) == expected
    assert strat_close.recorded_points[4][2] == expected


def test_bar0_funding_and_1d_bars_do_not_retroactively_charge_entry() -> None:
    start = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    bars_1d = pl.DataFrame(
        {
            "ts": [start + timedelta(days=i) for i in range(4)],
            "open": [1000.0] * 4,
            "high": [1005.0] * 4,
            "low": [995.0] * 4,
            "close": [1000.0] * 4,
            "volume": [100.0] * 4,
            "quote_volume": [100000.0] * 4,
            "trade_count": [50] * 4,
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))
    # 4 settlements covering day 0 (00, 08, 16) + boundary 01-02 00:00.
    f_ts = [start + timedelta(hours=h) for h in (0, 8, 16, 24)]
    funding_df = pl.DataFrame(
        {"ts": f_ts, "funding_rate": [0.01] * 4, "mark_price": [1000.0] * 4}
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))

    res, _ = run_nautilus_backtest_df(
        bars_1d, _payload(_LONG_SCRIPT, interval="1d"), funding_df=funding_df
    )
    # Opened at day 0 close (01-02 00:00) -> 0s old, must pay $0.
    assert Decimal(str(res.metrics.final_equity)) == Decimal("10000")
