"""Fixed registry of vetted built-in NautilusTrader strategies."""

from __future__ import annotations

from nautilus_trader.trading.config import StrategyConfig

from nt_engine.strategies.base import QuantBaseStrategy
from nt_engine.strategies.ema_cross_4 import EmaCross4Config, EmaCross4Strategy
from nt_engine.strategies.sma_crossover import SmaCrossoverConfig, SmaCrossoverStrategy

BUILTIN_STRATEGY_REGISTRY: dict[str, tuple[type[QuantBaseStrategy], type[StrategyConfig]]] = {
    "sma_crossover": (SmaCrossoverStrategy, SmaCrossoverConfig),
    "ema_cross_4": (EmaCross4Strategy, EmaCross4Config),
}

__all__ = [
    "BUILTIN_STRATEGY_REGISTRY",
    "EmaCross4Config",
    "EmaCross4Strategy",
    "QuantBaseStrategy",
    "SmaCrossoverConfig",
    "SmaCrossoverStrategy",
]
