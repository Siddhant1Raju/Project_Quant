"""Artifact JSON contract snapshot test for NautilusTrader backtest runs."""

from __future__ import annotations

import json
from pathlib import Path

import polars as pl

from nt_engine.runner import run_nautilus_backtest_df
from quant_engine.backtest.artifacts import save_backtest_artifacts

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "btcusdt_1h_small.parquet"

EXPECTED_TRADE_KEYS = {
    "fill_id",
    "venue_symbol",
    "side",
    "source",
    "time",
    "raw_price",
    "fill_price",
    "qty",
    "notional",
    "fee",
    "realized_pnl",
    "position_qty_after",
    "avg_entry_after",
    "cash_after",
    "is_close",
}

EXPECTED_METRICS_KEYS = {
    "initial_cash",
    "final_equity",
    "total_return_pct",
    "net_pnl",
    "total_fees",
    "max_drawdown_pct",
    "sharpe_ratio",
    "total_fills",
    "closed_trades",
    "win_rate_pct",
    "profit_factor",
}


def test_nautilus_artifact_schema_snapshot(tmp_path: Path) -> None:
    df = pl.read_parquet(FIXTURE_PATH).head(500)
    payload = {
        "run_id": "nt-schema-snap",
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
    result, _ = run_nautilus_backtest_df(df, payload)
    artifact_dir = save_backtest_artifacts(
        tmp_path,
        result,
        strategy_source="# builtin sma_crossover\n",
        metadata={
            "engine": "nautilus",
            "nt_version": "1.231.0",
            "funding_model": "none",
            "liquidation_model": "none",
        },
    )

    trades = json.loads((artifact_dir / "trades.json").read_text(encoding="utf-8"))
    metrics = json.loads((artifact_dir / "metrics.json").read_text(encoding="utf-8"))
    equity = json.loads((artifact_dir / "equity_curve.json").read_text(encoding="utf-8"))
    drawdown = json.loads((artifact_dir / "drawdown_curve.json").read_text(encoding="utf-8"))
    manifest = json.loads((artifact_dir / "manifest.json").read_text(encoding="utf-8"))

    assert len(trades) > 0
    for trade in trades:
        assert set(trade.keys()) == EXPECTED_TRADE_KEYS
        assert isinstance(trade["is_close"], bool)
    assert any(t["side"] == "SELL" and t["is_close"] is True for t in trades)

    assert set(metrics.keys()) == EXPECTED_METRICS_KEYS
    assert len(equity) == 500
    assert set(equity[0].keys()) == {"ts", "equity", "cash"}
    assert len(drawdown) == 500
    assert set(drawdown[0].keys()) == {"ts", "drawdown_pct"}
    assert manifest["engine"] == "nautilus"
    assert manifest["funding_model"] == "none"
    assert manifest["liquidation_model"] == "none"
