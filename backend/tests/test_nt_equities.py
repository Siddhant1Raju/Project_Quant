"""Tests for Phase 4A spot Equity instruments and DividendModule."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import polars as pl
from nautilus_trader.model.instruments import Equity

from nt_engine.dividends import load_dividend_schedule
from nt_engine.instruments import SimpleInstrumentSpec, build_equity, build_instrument_from_payload
from nt_engine.runner import run_nautilus_backtest_df
from quant_engine.data.corporate_actions import DividendAction


def _make_daily_bars(count: int = 8, price: float = 100.0) -> pl.DataFrame:
    start = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    return pl.DataFrame(
        {
            "ts": [start + timedelta(days=i) for i in range(count)],
            "open": [price] * count,
            "high": [price + 1.0] * count,
            "low": [price - 1.0] * count,
            "close": [price] * count,
            "volume": [10000.0] * count,
            "quote_volume": [10000.0 * price] * count,
            "trade_count": [100] * count,
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


_BUY_AND_HOLD = """
import polars as pl
def generate_signals(df, params):
    n = df.height
    sig = [0] * n
    if n > 0:
        sig[0] = 1
    return df.select(pl.col("ts"), pl.Series("signal", sig, dtype=pl.Int8))
"""

_FLAT = """
import polars as pl
def generate_signals(df, params):
    return df.select(pl.col("ts"), pl.Series("signal", [0] * df.height, dtype=pl.Int8))
"""


def test_build_equity_precision_and_lot_size() -> None:
    spec = SimpleInstrumentSpec(
        venue="alpaca_stocks",
        venue_symbol="AAPL",
        display_symbol="AAPL",
        base_asset="AAPL",
        quote_asset="USD",
        tick_size=Decimal("0.0100000000"),
        step_size=Decimal("1.0000000000"),
        min_notional=Decimal("1.00"),
        taker_fee_bps=Decimal("0"),
    )
    inst = build_equity(spec)
    assert isinstance(inst, Equity)
    assert str(inst.id) == "AAPL.ALPACA"
    assert inst.price_precision == 2
    assert inst.size_precision == 0
    assert inst.lot_size.as_decimal() == Decimal("1")

    via_payload = build_instrument_from_payload(
        {
            "venue": "yahoo",
            "venue_symbol": "RELIANCE.NS",
            "quote_asset": "INR",
            "tick_size": "0.05",
            "step_size": "1",
            "min_notional": "1",
        }
    )
    assert isinstance(via_payload, Equity)
    assert str(via_payload.id) == "RELIANCE.NS.YAHOO"


def test_equity_backtest_credits_dividend_with_usd_precision() -> None:
    bars = _make_daily_bars(8, price=100.0)
    dividends = [
        DividendAction(ex_date=date(2024, 12, 15), amount=5.0),  # before window -> ignored
        DividendAction(ex_date=date(2025, 1, 5), amount=1.25),  # in window
    ]
    start_ns = int(bars["ts"][0].timestamp() * 1_000_000_000)
    end_ns = int(bars["ts"][-1].timestamp() * 1_000_000_000)
    sched = load_dividend_schedule(dividends, start_ts_ns=start_ns, end_ts_ns=end_ns)
    assert len(sched) == 1

    payload = {
        "run_id": "eq-div-test",
        "script_id": "buy_hold",
        "source_code": _BUY_AND_HOLD,
        "venue": "alpaca_stocks",
        "venue_symbol": "AAPL",
        "display_symbol": "AAPL",
        "quote_asset": "USD",
        "interval": "1d",
        "tick_size": "0.01",
        "step_size": "1",
        "min_notional": "1",
        "taker_fee_bps": "0",
        "initial_cash": "10000",
        "params": {"pct_cash": "0.5"},
    }
    res, _ = run_nautilus_backtest_df(bars, payload, dividends=dividends)
    assert res.corporate_actions_model == "dividend_module"
    assert len(res.state.fills) == 1
    qty = res.state.fills[0].qty
    assert qty == Decimal("50")  # $5000 / $100 whole shares
    expected = Decimal("10000") + qty * Decimal("1.25")
    assert Decimal(str(res.metrics.final_equity)) == expected

    # Flat account receives $0 dividend.
    res_flat, _ = run_nautilus_backtest_df(
        bars, {**payload, "source_code": _FLAT}, dividends=dividends
    )
    assert Decimal(str(res_flat.metrics.final_equity)) == Decimal("10000")
