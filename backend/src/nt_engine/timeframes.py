"""Timeframe mapping between Project Quant interval strings and Nautilus BarSpecification."""

from __future__ import annotations

from nautilus_trader.model.enums import BarAggregation

_NS_PER_SECOND = 1_000_000_000

INTERVAL_TO_NT_SPEC: dict[str, tuple[int, BarAggregation]] = {
    "1m": (1, BarAggregation.MINUTE),
    "5m": (5, BarAggregation.MINUTE),
    "15m": (15, BarAggregation.MINUTE),
    "30m": (30, BarAggregation.MINUTE),
    "1h": (1, BarAggregation.HOUR),
    "4h": (4, BarAggregation.HOUR),
    "1d": (1, BarAggregation.DAY),
    "1w": (1, BarAggregation.WEEK),
}

_AGG_SECONDS: dict[BarAggregation, int] = {
    BarAggregation.MINUTE: 60,
    BarAggregation.HOUR: 3600,
    BarAggregation.DAY: 86_400,
    BarAggregation.WEEK: 604_800,
}


def interval_to_nt_spec(interval: str) -> tuple[int, BarAggregation]:
    """Convert a canonical repo interval string (e.g. '1h') to (step, BarAggregation)."""
    key = interval.strip()
    if key not in INTERVAL_TO_NT_SPEC:
        supported = ", ".join(sorted(INTERVAL_TO_NT_SPEC))
        raise ValueError(f"Unsupported Nautilus interval '{interval}'. Supported: {supported}")
    return INTERVAL_TO_NT_SPEC[key]


def timeframe_ns(step: int, aggregation: BarAggregation) -> int:
    """Return the bar duration in nanoseconds for a valid Nautilus bar specification."""
    if step <= 0:
        raise ValueError(f"Bar step must be positive, got {step}")
    if aggregation not in _AGG_SECONDS:
        raise ValueError(f"Unsupported bar aggregation '{aggregation}'")
    return step * _AGG_SECONDS[aggregation] * _NS_PER_SECOND
