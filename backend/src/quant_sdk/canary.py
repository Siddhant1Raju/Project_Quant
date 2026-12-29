"""Dependency-free vectorized prefix-truncation lookahead canary."""

from __future__ import annotations

import random
from collections.abc import Callable, Mapping
from typing import Any

import polars as pl


class CausalityViolationError(AssertionError):
    """Raised when a vectorized signal generator leaks future bar information."""


def verify_vectorized_prefix_canary(
    df: pl.DataFrame,
    signal_fn: Callable[[pl.DataFrame, Mapping[str, Any] | None], pl.DataFrame],
    params: Mapping[str, Any] | None = None,
    *,
    step: int = 25,
    random_samples: int = 5,
    seed: int = 42,
) -> list[int]:
    """Gate vectorized generate_signals(df): df[:k] output must equal df[:N][:k]."""
    ordered = df.sort("ts") if not df.is_empty() else df
    n = ordered.height
    if n == 0:
        return []

    full_sig = signal_fn(ordered, params)
    points = {1, n}
    points.update(range(step, n + 1, step))
    if n > 2 and random_samples > 0:
        rng = random.Random(seed)
        k_sample = min(random_samples, n - 2)
        points.update(rng.sample(range(2, n), k_sample))

    checkpoints = sorted(points)
    for k in checkpoints:
        prefix_sig = signal_fn(ordered.slice(0, k), params)
        expected = full_sig.slice(0, k)
        if not prefix_sig.equals(expected):
            raise CausalityViolationError(
                f"Vectorized prefix-truncation canary failed at k={k} (future lookahead detected)"
            )
    return checkpoints
