"""Backtest performance metrics (asset-class-aware Sharpe, drawdown, win rate, profit factor)."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal

import numpy as np

from quant_engine.data.calendars import annualization_days
from quant_engine.execution.types import FillRecord


@dataclass(frozen=True)
class EquityPoint:
    """Equity & drawdown snapshot at a single bar close."""

    ts: datetime
    equity: Decimal
    cash: Decimal
    drawdown_pct: float


@dataclass(frozen=True)
class BacktestMetrics:
    """Summary metrics computed from equity curve and fills."""

    initial_cash: float
    final_equity: float
    total_return_pct: float
    net_pnl: float
    total_fees: float
    max_drawdown_pct: float
    sharpe_ratio: float
    total_fills: int
    closed_trades: int
    win_rate_pct: float
    profit_factor: float | None


def compute_drawdown_series(points: list[tuple[datetime, Decimal, Decimal]]) -> list[EquityPoint]:
    """Compute equity curve with running peak drawdown percentage."""
    peak = Decimal("0")
    out: list[EquityPoint] = []
    for ts, equity, cash in points:
        if equity > peak:
            peak = equity
        dd_pct = float((peak - equity) / peak * Decimal("100")) if peak > Decimal("0") else 0.0
        out.append(EquityPoint(ts=ts, equity=equity, cash=cash, drawdown_pct=dd_pct))
    return out


def compute_daily_sharpe(
    equity_curve: list[EquityPoint],
    *,
    asset_class: str = "crypto",
) -> float:
    """Compute annualized Sharpe ratio on daily UTC returns (252 equities, 260 FX, 365 crypto)."""
    if len(equity_curve) < 2:
        return 0.0

    daily_equity: dict[date, float] = {}
    for pt in equity_curve:
        day = pt.ts.astimezone(UTC).date()
        daily_equity[day] = float(pt.equity)

    sorted_days = sorted(daily_equity)
    if len(sorted_days) < 2:
        return 0.0

    values = np.array([daily_equity[d] for d in sorted_days], dtype=np.float64)
    prev = values[:-1]
    valid = prev > 0.0
    if not np.all(valid):
        return 0.0

    returns = (values[1:] - prev) / prev
    if returns.size < 2:
        return 0.0
    std = float(np.std(returns, ddof=1))
    if std <= 0.0 or not math.isfinite(std):
        return 0.0
    mean = float(np.mean(returns))
    return (mean / std) * math.sqrt(annualization_days(asset_class))


def _net_closing_pnls(fills: tuple[FillRecord, ...]) -> list[float]:
    """Allocate entry fees pro-rata across closing fills (handles partial closes & reversals)."""
    open_qty: dict[str, Decimal] = {}
    unalloc_fee: dict[str, Decimal] = {}
    net_closes: list[float] = []
    for f in fills:
        sym = f.venue_symbol
        signed = f.qty if f.side == "BUY" else -f.qty
        prev = open_qty.get(sym, Decimal("0"))
        fee_pool = unalloc_fee.get(sym, Decimal("0"))
        if f.is_close and prev == 0:
            net_closes.append(float(f.realized_pnl - f.fee))
            continue
        if f.is_close or (prev != 0 and prev * signed < 0):
            abs_prev = abs(prev)
            closed = min(f.qty, abs_prev) if abs_prev > 0 else f.qty
            ratio = (closed / abs_prev) if abs_prev > 0 else Decimal("0")
            entry_fee_share = fee_pool * ratio
            exit_fee_share = f.fee * (closed / f.qty) if f.qty > 0 else f.fee
            net_closes.append(float(f.realized_pnl - exit_fee_share - entry_fee_share))
            rem_fee = fee_pool - entry_fee_share
            new_signed = prev + signed
            if prev * new_signed < 0 and f.qty > 0:
                open_fee = f.fee - exit_fee_share
                open_qty[sym] = new_signed
                unalloc_fee[sym] = open_fee
            elif new_signed == 0:
                open_qty.pop(sym, None)
                unalloc_fee.pop(sym, None)
            else:
                open_qty[sym] = new_signed
                unalloc_fee[sym] = rem_fee
        else:
            if f.realized_pnl != 0:
                net_closes.append(float(f.realized_pnl - f.fee))
            open_qty[sym] = prev + signed
            unalloc_fee[sym] = fee_pool + f.fee
    return net_closes


def compute_metrics(
    points: list[tuple[datetime, Decimal, Decimal]],
    fills: tuple[FillRecord, ...],
    initial_cash: Decimal,
    *,
    asset_class: str = "crypto",
) -> tuple[BacktestMetrics, list[EquityPoint]]:
    """Compute summary metrics and drawdown series from bar-close equity points and fills."""
    equity_curve = compute_drawdown_series(points)
    final_equity = float(equity_curve[-1].equity) if equity_curve else float(initial_cash)
    init_f = float(initial_cash)
    net_pnl = final_equity - init_f
    total_return_pct = (net_pnl / init_f * 100.0) if init_f > 0.0 else 0.0
    max_dd = max((pt.drawdown_pct for pt in equity_curve), default=0.0)
    total_fees = float(sum((f.fee for f in fills), start=Decimal("0")))

    net_closes = _net_closing_pnls(fills)
    closed_trades = len(net_closes)
    wins = [p for p in net_closes if p > 0.0]
    losses = [-p for p in net_closes if p < 0.0]
    win_rate_pct = (len(wins) / closed_trades * 100.0) if closed_trades > 0 else 0.0
    gross_win = sum(wins)
    gross_loss = sum(losses)
    if gross_loss > 0.0:
        profit_factor: float | None = gross_win / gross_loss
    elif gross_win > 0.0:
        profit_factor = None
    else:
        profit_factor = 0.0

    metrics = BacktestMetrics(
        initial_cash=init_f,
        final_equity=final_equity,
        total_return_pct=total_return_pct,
        net_pnl=net_pnl,
        total_fees=total_fees,
        max_drawdown_pct=max_dd,
        sharpe_ratio=compute_daily_sharpe(equity_curve, asset_class=asset_class),
        total_fills=len(fills),
        closed_trades=closed_trades,
        win_rate_pct=win_rate_pct,
        profit_factor=profit_factor,
    )
    return metrics, equity_curve
