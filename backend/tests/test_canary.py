"""Unit tests for the dependency-free vectorized prefix-truncation lookahead canary."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import polars as pl
import pytest

from quant_sdk.canary import CausalityViolationError, verify_vectorized_prefix_canary


def _make_df(n: int = 60) -> pl.DataFrame:
    t0 = datetime(2025, 1, 1, 0, 0, tzinfo=UTC)
    return pl.DataFrame(
        {
            "ts": [t0 + timedelta(hours=i) for i in range(n)],
            "close": [100.0 + float(i) for i in range(n)],
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


def _causal_signals(df: pl.DataFrame, _params: Mapping[str, Any] | None) -> pl.DataFrame:
    return df.select(
        pl.col("ts"),
        pl.col("close").rolling_mean(window_size=5, min_samples=1).alias("ma"),
    )


def _lookahead_signals(df: pl.DataFrame, _params: Mapping[str, Any] | None) -> pl.DataFrame:
    return df.select(
        pl.col("ts"),
        pl.col("close").shift(-1).alias("future_close"),
    )


def test_canary_passes_for_causal_generator() -> None:
    df = _make_df(60)
    checkpoints = verify_vectorized_prefix_canary(df, _causal_signals)
    assert 1 in checkpoints
    assert 60 in checkpoints


def test_canary_rejects_future_lookahead() -> None:
    df = _make_df(60)
    with pytest.raises(CausalityViolationError, match="future lookahead detected"):
        verify_vectorized_prefix_canary(df, _lookahead_signals)
