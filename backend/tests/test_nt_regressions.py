"""Regression tests covering fresh-context review findings for Phase 1."""

from __future__ import annotations

from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest

from nt_engine.runner import run_nautilus_backtest_df
from quant_engine.backtest.artifacts import save_backtest_artifacts
from quant_engine.backtest.engine import run_on_bar_backtest
from quant_engine.execution import InstrumentSpec
from quant_sdk.strategies.sma_crossover import SmaCrossoverStrategy
from worker.research_runner import run_research_payload

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "btcusdt_1h_small.parquet"


def _base_payload(venue: str = "binance_spot", **overrides: object) -> dict[str, object]:
    payload: dict[str, object] = {
        "run_id": "nt-regression",
        "script_id": "sma_crossover",
        "venue": venue,
        "venue_symbol": "BTCUSDT",
        "display_symbol": "BTCUSDT",
        "base_asset": "BTC",
        "quote_asset": "USDT",
        "interval": "1h",
        "tick_size": "0.01",
        "step_size": "0.001" if venue == "binance_futures" else "0.00001",
        "min_notional": "10.00",
        "taker_fee_bps": "4" if venue == "binance_futures" else "10",
        "initial_cash": "10000",
        "params": {"fast": 10, "slow": 20, "pct_cash": "0.95"},
    }
    payload.update(overrides)
    return payload


def test_legacy_backtest_sets_is_close_for_monte_carlo(tmp_path: Path) -> None:
    df = pl.read_parquet(FIXTURE_PATH).head(500)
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
        run_id="legacy-mc-check",
    )
    assert legacy.metrics.closed_trades > 0
    assert all(f.is_close for f in legacy.state.fills if f.side == "SELL")

    save_backtest_artifacts(tmp_path, legacy, strategy_source="# legacy\n", metadata={})
    mc = run_research_payload(
        {
            "job_type": "monte_carlo",
            "run_id": "mc-from-legacy",
            "data_dir": str(tmp_path),
            "params": {"source_run_id": "legacy-mc-check", "num_paths": 50},
            "seed": 42,
        }
    )
    assert mc["metrics"]["observations"] == legacy.metrics.closed_trades


def test_signal_replay_cancels_orphan_bracket_and_handles_nan() -> None:
    df = pl.read_parquet(FIXTURE_PATH).head(30)
    # Trade 1 at bar 5 with tight SL/TP; Trade 2 at bar 12 with NaN SL/TP (no bracket).
    # Exit Trade 2 explicitly at bar 20; Trade 1's orphan TP must NOT close Trade 2 early.
    script = """
import polars as pl
def generate_signals(df, params):
    n = df.height
    sig = [0] * n
    sl = [float("nan")] * n
    tp = [float("nan")] * n
    closes = df["close"].to_list()
    if n > 5:
        sig[5] = 1
        sl[5] = closes[5] * 0.995
        tp[5] = closes[5] * 1.005
    if n > 12:
        sig[12] = 1
    if n > 20:
        sig[20] = -1
    return df.select(
        pl.col("ts"),
        pl.Series("signal", sig, dtype=pl.Int8),
        pl.Series("sl_price", sl, dtype=pl.Float64),
        pl.Series("tp_price", tp, dtype=pl.Float64),
    )
"""
    res, strat = run_nautilus_backtest_df(
        df, _base_payload(script_id="custom_bracket", source_code=script)
    )
    fills = res.state.fills
    assert len(fills) == 4
    # Trade 1 exited via sl_hit or tp_hit; Trade 2 MUST exit via bar_open at bar 20.
    assert fills[1].source in ("sl_hit", "tp_hit")
    assert fills[3].source == "bar_open"
    assert fills[3].time == df["ts"][20] + (df["ts"][1] - df["ts"][0])

    # Intrabar exit at bar k must NOT overwrite bar k-1 cash to post-exit cash.
    exit_ts = fills[1].time
    exit_bar_open = exit_ts - (df["ts"][1] - df["ts"][0])
    idx = [pt[0] for pt in strat.recorded_points].index(exit_bar_open)
    assert strat.recorded_points[idx - 1][2] != fills[1].cash_after


def test_spot_rejects_allow_short_and_futures_applies_leverage() -> None:
    df = pl.read_parquet(FIXTURE_PATH).head(250)
    with pytest.raises(ValueError, match="allow_short=True is only supported"):
        run_nautilus_backtest_df(
            df,
            _base_payload(
                venue="binance_spot", params={"fast": 10, "slow": 20, "allow_short": True}
            ),
        )

    fut_res, _ = run_nautilus_backtest_df(
        df,
        _base_payload(
            venue="binance_futures",
            params={"fast": 10, "slow": 20, "pct_cash": "0.95", "leverage": 5},
        ),
    )
    assert len(fut_res.state.fills) > 0
    # 5x leverage on $10k should open well above $10k notional (around ~$47k).
    assert fut_res.state.fills[0].notional > Decimal("30000")


def test_ema_cross_4_runs_end_to_end() -> None:
    df = pl.read_parquet(FIXTURE_PATH)
    res, _ = run_nautilus_backtest_df(
        df,
        _base_payload(
            script_id="ema_cross_4", params={"ema1": 8, "ema2": 13, "ema3": 21, "ema4": 55}
        ),
    )
    assert res.metrics.total_fills > 0
    assert res.metrics.closed_trades > 0
