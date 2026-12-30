"""End-to-end Nautilus backtest & unadjusted execution-roll tests for dated futures."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import polars as pl
import pytest
from nautilus_trader.model.enums import AssetClass
from nautilus_trader.model.instruments import FuturesContract

from nt_engine.futures_roll_exec import run_dated_futures_roll_backtest
from nt_engine.instruments import build_futures_contract, build_instrument_from_payload
from nt_engine.rollover import ContractRollEntry
from nt_engine.runner import run_nautilus_backtest_df


def _daily_bars(start: date, closes: list[float]) -> pl.DataFrame:
    ts = [
        datetime(start.year, start.month, start.day, tzinfo=UTC) + timedelta(days=i)
        for i in range(len(closes))
    ]
    return pl.DataFrame(
        {
            "ts": ts,
            "open": closes,
            "high": [c + 2.0 for c in closes],
            "low": [c - 2.0 for c in closes],
            "close": closes,
            "volume": [100.0] * len(closes),
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


def test_build_instrument_from_payload_dated_futures() -> None:
    inst = build_instrument_from_payload(
        {
            "venue": "comex",
            "venue_symbol": "GCZ25",
            "underlying": "GC",
            "asset_class": "commodity",
            "tick_size": "0.10",
            "step_size": "1",
            "min_notional": "1",
            "multiplier": "100",
            "taker_fee_bps": "1",
            "margin_init": "0.05",
            "margin_maint": "0.025",
            "activation_ns": 0,
            "expiration_ns": 1_800_000_000_000_000_000,
        }
    )
    assert isinstance(inst, FuturesContract)
    assert str(inst.id) == "GCZ25.COMEX"
    assert inst.asset_class == AssetClass.COMMODITY
    assert inst.multiplier.as_decimal() == Decimal("100")
    assert inst.margin_init == Decimal("0.05")
    assert inst.margin_maint == Decimal("0.025")

    with pytest.raises(ValueError, match="expiration_ns"):
        build_instrument_from_payload(
            {
                "venue": "cme",
                "venue_symbol": "6EZ25",
                "tick_size": "0.00005",
                "step_size": "1",
                "min_notional": "1",
            }
        )
    for bad in (
        {"margin_init": "Infinity"},
        {"step_size": "0"},
        {"step_size": "0.5"},
        {"expiration_ns": True},
        {"asset_class": ""},
    ):
        base = {
            "venue": "comex",
            "venue_symbol": "GCZ25",
            "tick_size": "0.10",
            "step_size": "1",
            "min_notional": "1",
            "multiplier": "100",
            "expiration_ns": 1_800_000_000_000_000_000,
        }
        with pytest.raises(ValueError):
            build_instrument_from_payload({**base, **bad})


def test_runner_supports_dated_futures_standard_margin_and_shorts() -> None:
    closes = [2000.0 + (i if i < 15 else 30 - i) * 5.0 for i in range(30)]
    df = _daily_bars(date(2025, 3, 1), closes)
    script = (
        "import polars as pl\n"
        "def generate_signals(df, params):\n"
        "    return df.select('ts').with_columns(\n"
        "        pl.when(pl.int_range(pl.len()) == 2).then(pl.lit(-1))"
        "        .when(pl.int_range(pl.len()) == 10).then(pl.lit(1))"
        "        .otherwise(pl.lit(0)).alias('signal')\n"
        "    )\n"
    )
    result, strategy = run_nautilus_backtest_df(
        df,
        {
            "run_id": "test-gc-short",
            "venue": "comex",
            "venue_symbol": "GCZ25",
            "underlying": "GC",
            "asset_class": "commodity",
            "interval": "1d",
            "script_id": "custom_gc_short",
            "source_code": script,
            "tick_size": "0.10",
            "step_size": "1",
            "min_notional": "1",
            "multiplier": "100",
            "taker_fee_bps": "1",
            "margin_init": "0.05",
            "margin_maint": "0.025",
            "activation_ns": 0,
            "expiration_ns": 1_800_000_000_000_000_000,
            "initial_cash": "500000",
            "params": {"allow_short": True, "leverage": 1},
        },
    )
    assert result.funding_model == "none"
    assert len(strategy.captured_fills) == 2
    assert strategy.captured_fills[0].side == "SELL"
    assert strategy.captured_fills[1].side == "BUY"
    assert strategy.captured_fills[1].is_close is True
    # Entry @ 2010, cover @ 2050 -> (2010 - 2050) * 100 = -4000 gross PnL (scaled by qty).
    entry_f, exit_f = strategy.captured_fills
    expected_gross = (entry_f.fill_price - exit_f.fill_price) * entry_f.qty * Decimal("100")
    assert exit_f.realized_pnl == expected_gross


def test_execution_roll_replay_uses_unadjusted_prices_and_pays_both_legs() -> None:
    gc1_entry = ContractRollEntry(
        "GCJ25",
        "GC",
        "COMEX",
        "commodity",
        date(2025, 3, 28),
        date(2025, 4, 28),
        date(2025, 3, 3),
        Decimal("100"),
    )
    gc2_entry = ContractRollEntry(
        "GCM25",
        "GC",
        "COMEX",
        "commodity",
        date(2025, 5, 30),
        date(2025, 6, 26),
        date(2025, 5, 25),
        Decimal("100"),
    )
    gc1 = build_futures_contract(
        contract_code="GCJ25",
        exchange="COMEX",
        underlying="GC",
        asset_class="commodity",
        currency="USD",
        tick_size=Decimal("0.10"),
        multiplier=Decimal("100"),
        activation_ns=0,
        expiration_ns=1_800_000_000_000_000_000,
        fee_bps=Decimal("1"),
    )
    gc2 = build_futures_contract(
        contract_code="GCM25",
        exchange="COMEX",
        underlying="GC",
        asset_class="commodity",
        currency="USD",
        tick_size=Decimal("0.10"),
        multiplier=Decimal("100"),
        activation_ns=0,
        expiration_ns=1_800_000_000_000_000_000,
        fee_bps=Decimal("1"),
    )
    # GCJ25 trades 2000 (Mar 1), 2005 (Mar 2), 2010 (Mar 3 roll_date).
    # GCM25 trades 2025 (Mar 4 open after roll), 2030 (Mar 5).
    df1 = _daily_bars(date(2025, 3, 1), [2000.0, 2005.0, 2010.0])
    df2 = _daily_bars(date(2025, 3, 4), [2025.0, 2030.0])

    result, strategy = run_dated_futures_roll_backtest(
        [(gc1_entry, gc1, df1), (gc2_entry, gc2, df2)],
        run_id="test-gc-roll",
        interval="1d",
        initial_cash=Decimal("100000"),
        target_qty=1,
    )
    fills = strategy.captured_fills
    assert len(fills) == 3
    assert (fills[0].venue_symbol, fills[0].side, fills[0].fill_price, fills[0].is_close) == (
        "GCJ25",
        "BUY",
        Decimal("2000.0"),
        False,
    )
    assert (fills[1].venue_symbol, fills[1].side, fills[1].fill_price, fills[1].is_close) == (
        "GCJ25",
        "SELL",
        Decimal("2010.0"),
        True,
    )
    assert (fills[2].venue_symbol, fills[2].side, fills[2].fill_price, fills[2].is_close) == (
        "GCM25",
        "BUY",
        Decimal("2025.0"),
        False,
    )
    # Leg 1 gross PnL: (2010 - 2000) * 100 = +1000.00; fees on all 3 legs at 1 bps.
    assert fills[1].realized_pnl == Decimal("1000.00")
    assert fills[0].fee == Decimal("20.00")
    assert fills[1].fee == Decimal("20.10")
    assert fills[2].fee == Decimal("20.25")
    # Same-bar MARKET fill fees are reflected immediately on recorded_points.
    assert strategy.recorded_points[0][2] == Decimal("99980.00")
    assert result.metrics is not None

    # Reject duplicate contract codes, mixed venues, and under-margined accounts.
    with pytest.raises(ValueError, match="Duplicate contract_code"):
        run_dated_futures_roll_backtest(
            [(gc1_entry, gc1, df1), (gc1_entry, gc1, df1)],
            run_id="dup",
            interval="1d",
            initial_cash=Decimal("100000"),
        )
    cl2 = build_futures_contract(
        contract_code="CLM25",
        exchange="NYMEX",
        underlying="CL",
        asset_class="commodity",
        currency="USD",
        tick_size=Decimal("0.01"),
        multiplier=Decimal("1000"),
        activation_ns=0,
        expiration_ns=1_800_000_000_000_000_000,
    )
    cl_entry = ContractRollEntry(
        "CLM25",
        "CL",
        "NYMEX",
        "commodity",
        date(2025, 5, 1),
        date(2025, 5, 20),
        date(2025, 4, 25),
        Decimal("1000"),
    )
    with pytest.raises(ValueError, match="share one venue"):
        run_dated_futures_roll_backtest(
            [(gc1_entry, gc1, df1), (cl_entry, cl2, df2)],
            run_id="mixed",
            interval="1d",
            initial_cash=Decimal("100000"),
        )
    with pytest.raises(ValueError, match="Insufficient initial margin"):
        run_dated_futures_roll_backtest(
            [(gc1_entry, gc1, df1), (gc2_entry, gc2, df2)],
            run_id="low-margin",
            interval="1d",
            initial_cash=Decimal("1000"),
        )


def test_signal_replay_short_brackets_and_bad_signal_values() -> None:
    closes = [2000.0, 2000.0, 2000.0, 2050.0, 2100.0] + [2100.0] * 25
    df = _daily_bars(date(2025, 3, 1), closes)
    script = (
        "import polars as pl\n"
        "def generate_signals(df, params):\n"
        "    return df.select('ts').with_columns(\n"
        "        pl.when(pl.int_range(pl.len()) == 2).then(pl.lit(-1))\n"
        "        .otherwise(pl.lit(0)).alias('signal'),\n"
        "        pl.when(pl.int_range(pl.len()) == 2).then(pl.lit(2020.0))\n"
        "        .otherwise(pl.lit(None)).alias('sl_price'),\n"
        "        pl.when(pl.int_range(pl.len()) == 2).then(pl.lit(1900.0))\n"
        "        .otherwise(pl.lit(None)).alias('tp_price'),\n"
        "    )\n"
    )
    _res, strat = run_nautilus_backtest_df(
        df,
        {
            "run_id": "test-gc-short-sl",
            "venue": "comex",
            "venue_symbol": "GCZ25",
            "interval": "1d",
            "script_id": "short_sl",
            "source_code": script,
            "tick_size": "0.10",
            "step_size": "1",
            "multiplier": "100",
            "taker_fee_bps": "1",
            "margin_init": "0.20",
            "margin_maint": "0.10",
            "expiration_ns": 1_800_000_000_000_000_000,
            "initial_cash": "250000",
            "params": {"allow_short": True, "leverage": 10},
        },
    )
    fills = strat.captured_fills
    assert len(fills) == 2
    assert fills[0].side == "SELL"
    assert fills[1].side == "BUY" and fills[1].is_close is True and fills[1].source == "sl_hit"
    # Leverage capped at 1 / margin_init (5x), never over-leveraging to 10x.
    assert fills[0].qty * fills[0].fill_price * Decimal("100") * Decimal("0.20") <= Decimal(
        "250000"
    )

    from nt_engine.strategies.signal_replay import _parse_signal_int

    assert _parse_signal_int(None) == 0
    assert _parse_signal_int(True) == 0
    assert _parse_signal_int(float("nan")) == 0
    assert _parse_signal_int("1.0") == 0
    assert _parse_signal_int("-1") == -1
