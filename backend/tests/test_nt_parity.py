"""Golden regression test for NautilusTrader backtest determinism and accounting."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import polars as pl

from nt_engine.runner import run_nautilus_backtest_df

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "btcusdt_1h_small.parquet"


def test_sma_crossover_nautilus_determinism_and_accounting() -> None:
    df = pl.read_parquet(FIXTURE_PATH)
    nt_payload = {
        "run_id": "nautilus-golden",
        "script_id": "sma_crossover",
        "venue": "binance_spot",
        "venue_symbol": "BTCUSDT",
        "display_symbol": "BTCUSDT",
        "base_asset": "BTC",
        "quote_asset": "USDT",
        "interval": "1h",
        "tick_size": "0.01",
        "step_size": "0.00001",
        "min_notional": "10.00",
        "taker_fee_bps": "10",
        "initial_cash": "10000",
        "params": {"fast": 10, "slow": 20, "pct_cash": "0.95"},
    }
    res1, strat1 = run_nautilus_backtest_df(df, nt_payload)
    res2, strat2 = run_nautilus_backtest_df(df, nt_payload)

    assert len(res1.state.fills) > 10
    assert strat1.signal_bar_indices == strat2.signal_bar_indices
    assert res1.metrics == res2.metrics

    # Spot long-only alternates BUY (open) / SELL (close) cleanly.
    sides = [f.side for f in res1.state.fills]
    assert sides[0] == "BUY"
    for i, fill in enumerate(res1.state.fills):
        assert fill.side == ("BUY" if i % 2 == 0 else "SELL")
        assert fill.is_close == (i % 2 == 1)

    # Exact gross PnL - fees conservation matches equity delta when flat at end.
    sum_gross = sum((f.realized_pnl for f in res1.state.fills), start=Decimal("0"))
    sum_fees = sum((f.fee for f in res1.state.fills), start=Decimal("0"))
    if res1.state.fills[-1].position_qty_after == 0:
        final_eq = res1.equity_curve[-1].equity
        assert abs((sum_gross - sum_fees) - (final_eq - Decimal("10000"))) < Decimal("0.01")
