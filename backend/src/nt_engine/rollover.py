"""Futures contract rollover schedules, live roll alerts, and continuous signal stitching."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import polars as pl


@dataclass(frozen=True)
class ContractRollEntry:
    """Single dated futures contract entry in a root symbol's roll schedule."""

    contract_code: str
    underlying: str
    exchange: str
    asset_class: str  # "fx" | "commodity"
    first_notice_date: date
    expiration_date: date
    roll_date: date
    multiplier: Decimal


@dataclass(frozen=True)
class RollAlert:
    """Live roll-window warning emitted when a contract approaches roll/first notice."""

    contract_code: str
    roll_date: date
    days_remaining: int
    block_new_entries: bool
    message: str


def resolve_roll_date(
    first_notice_date: date,
    expiration_date: date,
    *,
    days_before: int = 5,
) -> date:
    """Choose deterministic roll date N days before the earlier of FND or expiration."""
    if days_before < 0:
        raise ValueError(f"days_before must be >= 0, got {days_before}")
    cutoff = min(first_notice_date, expiration_date)
    return cutoff - timedelta(days=days_before)


def _sorted_schedule(schedule: Sequence[ContractRollEntry]) -> list[ContractRollEntry]:
    return sorted(schedule, key=lambda c: (c.roll_date, c.expiration_date, c.contract_code))


def active_contract_at(
    schedule: Sequence[ContractRollEntry],
    as_of: date,
) -> ContractRollEntry | None:
    """Return the concrete front-month execution contract active on ``as_of``."""
    for entry in _sorted_schedule(schedule):
        if as_of < entry.roll_date:
            return entry
    return None


def check_live_roll_alert(
    schedule: Sequence[ContractRollEntry],
    contract_code: str,
    as_of: date,
    *,
    alert_days: int = 5,
) -> RollAlert | None:
    """Return a RollAlert when ``contract_code`` is within ``alert_days`` of or past roll_date."""
    target = contract_code.strip().upper()
    for entry in schedule:
        if entry.contract_code.strip().upper() != target:
            continue
        remaining = (entry.roll_date - as_of).days
        if remaining <= 0:
            return RollAlert(
                contract_code=entry.contract_code,
                roll_date=entry.roll_date,
                days_remaining=remaining,
                block_new_entries=True,
                message=(
                    f"Contract {entry.contract_code} is past roll date "
                    f"{entry.roll_date.isoformat()} ({abs(remaining)}d overdue); "
                    "new entries blocked (alert_only policy)"
                ),
            )
        if remaining <= alert_days:
            return RollAlert(
                contract_code=entry.contract_code,
                roll_date=entry.roll_date,
                days_remaining=remaining,
                block_new_entries=True,
                message=(
                    f"Contract {entry.contract_code} is {remaining}d from roll date "
                    f"{entry.roll_date.isoformat()}; new entries blocked (alert_only policy)"
                ),
            )
        return None
    return None


def _normalize_utc_ts(df: pl.DataFrame, contract_code: str) -> pl.DataFrame:
    dtype = df.schema.get("ts")
    if not isinstance(dtype, pl.Datetime):
        raise ValueError(f"Contract '{contract_code}' 'ts' column must be Datetime, got {dtype}")
    if dtype.time_zone is None:
        raise ValueError(f"Contract '{contract_code}' 'ts' column must be timezone-aware UTC")
    if dtype.time_zone != "UTC":
        return df.with_columns(pl.col("ts").dt.convert_time_zone("UTC"))
    return df


def _slice_segments(
    contracts: dict[str, pl.DataFrame],
    schedule: Sequence[ContractRollEntry],
) -> list[tuple[ContractRollEntry, pl.DataFrame]]:
    ordered = _sorted_schedule(schedule)
    segments: list[tuple[ContractRollEntry, pl.DataFrame]] = []
    prev_roll_dt: datetime | None = None
    last_idx = len(ordered) - 1
    for idx, entry in enumerate(ordered):
        roll_dt = datetime(
            entry.roll_date.year, entry.roll_date.month, entry.roll_date.day, tzinfo=UTC
        )
        df = contracts.get(entry.contract_code)
        if df is not None and not df.is_empty():
            seg = _normalize_utc_ts(df, entry.contract_code).sort("ts")
            if prev_roll_dt is not None:
                seg = seg.filter(pl.col("ts") >= prev_roll_dt)
            if idx < last_idx:
                seg = seg.filter(pl.col("ts") < roll_dt)
            if not seg.is_empty():
                segments.append((entry, seg))
        # Always advance prev_roll_dt so a missing contract never bleeds into the next window.
        prev_roll_dt = roll_dt
    return segments


def _check_roll_gap(
    prev_code: str,
    next_code: str,
    last_ts: datetime,
    next_first_ts: datetime,
    max_roll_gap: timedelta | None,
) -> None:
    if max_roll_gap is None:
        return
    gap = next_first_ts - last_ts
    if gap > max_roll_gap:
        raise ValueError(
            f"Roll gap between {prev_code} ({last_ts.isoformat()}) and {next_code} "
            f"({next_first_ts.isoformat()}) is {gap}, exceeding max_roll_gap={max_roll_gap}"
        )


def build_panama_adjusted_series(
    contracts: dict[str, pl.DataFrame],
    schedule: Sequence[ContractRollEntry],
    *,
    max_roll_gap: timedelta | None = timedelta(days=7),
) -> pl.DataFrame:
    """Build additive (Panama) back-adjusted continuous series for **signals only**.

    Never submit live/execution fills against back-adjusted prices.
    """
    segments = _slice_segments(contracts, schedule)
    if not segments:
        return pl.DataFrame()

    # Work backward from the most recent segment (offset=0), adjusting older segments additively.
    adjusted: list[pl.DataFrame] = []
    cum_offset = 0.0
    next_first_open: float | None = None
    next_first_ts: datetime | None = None
    next_code = ""
    for entry, seg in reversed(segments):
        if next_first_open is not None and next_first_ts is not None:
            _check_roll_gap(
                entry.contract_code, next_code, seg["ts"][-1], next_first_ts, max_roll_gap
            )
            last_close = float(seg["close"][-1])
            cum_offset += next_first_open - last_close
        adj_seg = seg.with_columns(
            (pl.col("open") + cum_offset).alias("open"),
            (pl.col("high") + cum_offset).alias("high"),
            (pl.col("low") + cum_offset).alias("low"),
            (pl.col("close") + cum_offset).alias("close"),
            pl.lit(entry.contract_code).alias("contract_code"),
        )
        adjusted.append(adj_seg)
        next_first_open = float(seg["open"][0])
        next_first_ts = seg["ts"][0]
        next_code = entry.contract_code
    return pl.concat(reversed(adjusted)).sort("ts")


def build_ratio_adjusted_series(
    contracts: dict[str, pl.DataFrame],
    schedule: Sequence[ContractRollEntry],
    *,
    max_roll_gap: timedelta | None = timedelta(days=7),
) -> pl.DataFrame:
    """Build multiplicative (ratio) back-adjusted continuous series for **% returns/research**."""
    segments = _slice_segments(contracts, schedule)
    if not segments:
        return pl.DataFrame()

    adjusted: list[pl.DataFrame] = []
    cum_ratio = 1.0
    next_first_open: float | None = None
    next_first_ts: datetime | None = None
    next_code = ""
    for entry, seg in reversed(segments):
        if next_first_open is not None and next_first_ts is not None:
            _check_roll_gap(
                entry.contract_code, next_code, seg["ts"][-1], next_first_ts, max_roll_gap
            )
            last_close = float(seg["close"][-1])
            if last_close <= 0.0 or next_first_open <= 0.0:
                raise ValueError(
                    f"Ratio adjustment requires positive prices across {entry.contract_code} "
                    f"({last_close}) -> {next_code} ({next_first_open}); use Panama instead"
                )
            cum_ratio *= next_first_open / last_close
        adj_seg = seg.with_columns(
            (pl.col("open") * cum_ratio).alias("open"),
            (pl.col("high") * cum_ratio).alias("high"),
            (pl.col("low") * cum_ratio).alias("low"),
            (pl.col("close") * cum_ratio).alias("close"),
            pl.lit(entry.contract_code).alias("contract_code"),
        )
        adjusted.append(adj_seg)
        next_first_open = float(seg["open"][0])
        next_first_ts = seg["ts"][0]
        next_code = entry.contract_code
    return pl.concat(reversed(adjusted)).sort("ts")
