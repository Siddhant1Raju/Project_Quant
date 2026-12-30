"""Gated Phase 1.5 perpetual funding SimulationModule for NautilusTrader 1.231.0."""

from __future__ import annotations

import logging
import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import polars as pl
from nautilus_trader.backtest.modules import SimulationModule, SimulationModuleConfig
from nautilus_trader.model.data import Bar
from nautilus_trader.model.enums import PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Currency, Money

logger = logging.getLogger(__name__)
_EIGHT_HOURS_NS = 8 * 3600 * 1_000_000_000


@dataclass(frozen=True)
class FundingEvent:
    """Single preloaded funding settlement point."""

    ts_ns: int
    rate: Decimal
    mark_price: Decimal | None = None


@dataclass(frozen=True)
class FundingSettlement:
    """Recorded funding cash adjustment emitted by FundingModule."""

    ts_ns: int
    signed_qty: Decimal
    mark_price: Decimal
    rate: Decimal
    cash_adjustment: Decimal


def load_funding_schedule(
    funding_df: pl.DataFrame,
    *,
    mark_df: pl.DataFrame | None = None,
    start_ts_ns: int | None = None,
    end_ts_ns: int | None = None,
) -> tuple[FundingEvent, ...]:
    """Convert Project Quant funding.parquet (and optional mark_candles) into sorted events."""
    if funding_df.is_empty():
        return ()
    missing = {"ts", "funding_rate"} - set(funding_df.columns)
    if missing:
        raise ValueError(f"funding_df missing required columns: {sorted(missing)}")

    mark_map: dict[int, Decimal] = {}
    if mark_df is not None and not mark_df.is_empty() and {"ts", "close"}.issubset(mark_df.columns):
        m_sorted = mark_df.filter(pl.col("ts").is_not_null()).sort("ts")
        if not m_sorted.is_empty():
            m_ts = m_sorted.get_column("ts").dt.epoch("ns").to_list()
            m_closes = m_sorted.get_column("close").to_list()
            for ts_val, close_val in zip(m_ts, m_closes, strict=True):
                if (
                    close_val is not None
                    and math.isfinite(float(close_val))
                    and float(close_val) > 0
                ):
                    mark_map[int(ts_val)] = Decimal(str(close_val))

    f_sorted = (
        funding_df.filter(pl.col("ts").is_not_null())
        .sort("ts")
        .unique(subset=["ts"], keep="last", maintain_order=True)
    )
    if f_sorted.is_empty():
        return ()

    ts_list = f_sorted.get_column("ts").dt.epoch("ns").to_list()
    events: list[FundingEvent] = []
    for i, row in enumerate(f_sorted.iter_rows(named=True)):
        ts_ns = int(ts_list[i])
        if start_ts_ns is not None and ts_ns < start_ts_ns:
            continue
        if end_ts_ns is not None and ts_ns > end_ts_ns:
            continue
        raw_rate = row.get("funding_rate")
        if raw_rate is None or not math.isfinite(float(raw_rate)):
            continue
        rate = Decimal(str(raw_rate))
        if rate == 0:
            continue

        raw_mark = row.get("mark_price")
        if raw_mark is not None and math.isfinite(float(raw_mark)) and float(raw_mark) > 0:
            mark_px: Decimal | None = Decimal(str(raw_mark))
        else:
            mark_px = mark_map.get(ts_ns)
        events.append(FundingEvent(ts_ns=ts_ns, rate=rate, mark_price=mark_px))
    return tuple(events)


class FundingModuleConfig(SimulationModuleConfig):  # type: ignore[misc]
    """Empty config required by SimulationModule base class."""


class FundingModule(SimulationModule):  # type: ignore[misc]
    """Settles preloaded perpetual funding payments in SimulationModule.pre_process(Bar).

    Verified in Nautilus 1.231.0: BacktestEngine calls ``pre_process(Bar)`` BEFORE
    ``Strategy.on_bar`` and ``on_order_filled``, and ``process(ts_now)`` AFTER both.
    Settling in ``pre_process`` charges the position held during the bar (never a
    0-second-old position opened at bar close, and never skipping a position closed at
    bar close) and keeps bar-close equity curves and sizing synchronized.

    Note: ``adjust_account`` permits negative balances until liquidation is implemented.
    """

    def __init__(
        self,
        config: FundingModuleConfig,
        *,
        instrument_id: InstrumentId,
        quote_currency: str,
        schedule: tuple[FundingEvent, ...],
    ) -> None:
        super().__init__(config)
        self._instrument_id = instrument_id
        self._quote_ccy = Currency.from_str(quote_currency.upper())
        self._quantum = Decimal(1).scaleb(-self._quote_ccy.precision)
        self._schedule = schedule
        self._idx = 0
        self._last_bar_ts_ns: int | None = None
        self.total_funding = Decimal("0")
        self.missing_mark_warnings = 0
        self.settlements: list[FundingSettlement] = []

    def _current_signed_qty(self) -> Decimal:
        positions = self.exchange.cache.positions_open(instrument_id=self._instrument_id)
        if not positions:
            return Decimal("0")
        total = Decimal("0")
        for pos in positions:
            total += Decimal(str(pos.signed_qty))
        return total

    def _resolve_mark_price(
        self,
        event: FundingEvent,
        fallback_mark: Decimal | None,
    ) -> Decimal | None:
        if event.mark_price is not None and event.mark_price > 0:
            return event.mark_price
        if fallback_mark is not None and fallback_mark > 0:
            return fallback_mark
        px = self.exchange.cache.price(self._instrument_id, PriceType.LAST)
        if px is None:
            return None
        dec: Decimal = px.as_decimal()
        return dec if dec > 0 else None

    def _settle_up_to(self, ts_now: int, *, fallback_mark: Decimal | None) -> None:
        is_coarse = (
            self._last_bar_ts_ns is not None and (ts_now - self._last_bar_ts_ns) > _EIGHT_HOURS_NS
        )
        self._last_bar_ts_ns = ts_now
        settled_in_bar = 0
        while self._idx < len(self._schedule) and ts_now >= self._schedule[self._idx].ts_ns:
            event = self._schedule[self._idx]
            self._idx += 1
            signed_qty = self._current_signed_qty()
            if signed_qty == 0:
                continue
            mark_px = self._resolve_mark_price(event, fallback_mark)
            if mark_px is None:
                continue
            settled_in_bar += 1
            if event.mark_price is None and (
                is_coarse or settled_in_bar > 1 or (ts_now - event.ts_ns) > _EIGHT_HOURS_NS
            ):
                self.missing_mark_warnings += 1
                logger.warning(
                    "FundingModule %s: coarse bar (>8h) missing mark_price for event ts_ns=%d; "
                    "falling back to bar close %s",
                    self._instrument_id,
                    event.ts_ns,
                    mark_px,
                )
            # Positive funding rate: longs pay (-), shorts receive (+).
            adjustment = (-signed_qty * mark_px * event.rate).quantize(
                self._quantum, rounding=ROUND_HALF_UP
            )
            if adjustment == 0:
                continue
            self.exchange.adjust_account(Money(adjustment, self._quote_ccy))
            self.total_funding += adjustment
            self.settlements.append(
                FundingSettlement(
                    ts_ns=event.ts_ns,
                    signed_qty=signed_qty,
                    mark_price=mark_px,
                    rate=event.rate,
                    cash_adjustment=adjustment,
                )
            )

    def pre_process(self, data: Any) -> None:
        if self.exchange is None or not isinstance(data, Bar):
            return
        if data.bar_type.instrument_id != self._instrument_id:
            return
        self._settle_up_to(int(data.ts_init), fallback_mark=data.close.as_decimal())

    def process(self, ts_now: int) -> None:
        # Settled in pre_process(Bar) so held positions are charged before on_bar/fills.
        _ = ts_now

    def reset(self) -> None:
        self._idx = 0
        self._last_bar_ts_ns = None
        self.total_funding = Decimal("0")
        self.missing_mark_warnings = 0
        self.settlements.clear()

    def log_diagnostics(self, logger: Any) -> None:
        logger.info(
            f"FundingModule settlements={len(self.settlements)} "
            f"net_funding={self.total_funding} {self._quote_ccy}"
        )
