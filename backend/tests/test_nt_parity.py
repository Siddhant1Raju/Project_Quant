"""Side-by-side parity test between legacy engine and NautilusTrader on frozen BTCUSDT 1h data."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import numpy as np
import polars as pl

from nt_engine.runner import run_nautilus_backtest_df
from quant_engine.backtest.engine import run_on_bar_backtest
from quant_engine.execution import InstrumentSpec
from quant_sdk.strategies.sma_crossover import SmaCrossoverStrategy

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "btcusdt_1h_small.parquet"


def test_sma_crossover_parity_signal_bars_and_equity_shape() -> None:
    df = pl.read_parquet(FIXTURE_PATH)
    params = {"fast": 10, "slow": 20, "pct_cash": "0.95"}

    inst = InstrumentSpec(
        venue="binance_spot",
        venue_symbol="BTCUSDT",
        tick_size=Decimal("0.01"),
        step_size=Decimal("0.00001"),
        min_notional=Decimal("10.00"),
        taker_fee_bps=Decimal("10"),
        slippage_bps=Decimal("0"),
    )
    legacy = run_on_bar_backtest(
        df,
        SmaCrossoverStrategy(params),
        inst,
        initial_cash=Decimal("10000"),
        params=params,
        run_id="legacy-parity",
    )

    nt_payload = {
        "run_id": "nautilus-parity",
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
        "params": params,
    }
    nt_res, nt_strat = run_nautilus_backtest_df(df, nt_payload)

    # Same trade count and exact same side sequence.
    legacy_sides = [f.side for f in legacy.state.fills]
    nt_sides = [f.side for f in nt_res.state.fills]
    assert len(nt_sides) > 10
    assert nt_sides == legacy_sides

    # Signal bar timing matches legacy (Nautilus fills at signal-bar close vs legacy t+1 open).
    bar_ts_list = df.sort("ts").get_column("ts").to_list()
    legacy_fill_bar_idx = [bar_ts_list.index(f.time) for f in legacy.state.fills]
    nt_signal_bar_idx = [idx for idx, _side in nt_strat.signal_bar_indices]
    assert [idx - 1 for idx in legacy_fill_bar_idx] == nt_signal_bar_idx

    # Equity curve shape correlation > 0.99.
    leg_eq = np.array([float(pt.equity) for pt in legacy.equity_curve], dtype=np.float64)
    nt_eq = np.array([float(pt.equity) for pt in nt_res.equity_curve], dtype=np.float64)
    assert leg_eq.shape == nt_eq.shape
    corr = float(np.corrcoef(leg_eq, nt_eq)[0, 1])
    assert corr > 0.99
