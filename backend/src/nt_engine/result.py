"""Minimal Nautilus BacktestResult DTO and structural Protocol for artifact writing."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from typing import Any, Protocol

from quant_engine.execution.types import FillRecord
from quant_engine.metrics import BacktestMetrics, EquityPoint


@dataclass(frozen=True)
class FillHolder:
    """Minimal state holder exposing captured fills to save_backtest_artifacts."""

    fills: tuple[FillRecord, ...]


@dataclass(frozen=True)
class BacktestResult:
    """Nautilus backtest result matching the artifact writer contract."""

    run_id: str
    state: FillHolder
    metrics: BacktestMetrics
    equity_curve: list[EquityPoint]
    funding_model: str = "none"
    corporate_actions_model: str = "none"


class BacktestResultLike(Protocol):
    """Structural Protocol satisfied by both legacy and Nautilus BacktestResult during Phase 1."""

    @property
    def run_id(self) -> str: ...
    @property
    def state(self) -> Any: ...
    @property
    def metrics(self) -> BacktestMetrics: ...
    @property
    def equity_curve(self) -> Sequence[EquityPoint]: ...
