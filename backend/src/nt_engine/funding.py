"""Gated Phase 1.5 perpetual funding SimulationModule for NautilusTrader 1.231.0."""

from __future__ import annotations

import math
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Any

import polars as pl
from nautilus_trader.backtest.modules import SimulationModule, SimulationModuleConfig
from nautilus_trader.model.enums import PriceType
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Currency, Money

_USDT_QUANT = Decimal("0.00000001")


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

    mark_map: dict[int, Decimal] = {}
    if mark_df is not None and not mark_df.is_empty() and "close" in mark_df.columns:
        m_sorted = mark_df.sort("ts")
        m_ts = m_sorted.get_column("ts").dt.epoch("ns").to_list()
        m_closes = m_sorted.get_column("close").to_list()
        for ts_val, close_val in zip(m_ts, m_closes, strict=True):
            if close_val is not None and math.isfinite(float(close_val)) and float(close_val) > 0:
                mark_map[int(ts_val)] = Decimal(str(close_val))

    f_sorted = funding_df.sort("ts")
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
    """Settles preloaded perpetual funding payments inside SimulationModule.process(ts_now).

    Verified in Nautilus 1.231.0: BacktestEngine calls ONLY ``process(ts_now)`` on modules
    (never ``pre_process`` / ``on_funding_rate``), accepts cash adjustments via
    ``self.exchange.adjust_account(Money(...))``, and requires ``log_diagnostics(logger)``.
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
        self._schedule = schedule
        self._idx = 0
        self.total_funding = Decimal("0")
        self.settlements: list[FundingSettlement] = []

    def _current_signed_qty(self) -> Decimal:
        positions = self.exchange.cache.positions_open(instrument_id=self._instrument_id)
        if not positions:
            return Decimal("0")
        total = Decimal("0")
        for pos in positions:
            total += Decimal(str(pos.signed_qty))
        return total

    def _resolve_mark_price(self, event: FundingEvent) -> Decimal | None:
        if event.mark_price is not None and event.mark_price > 0:
            return event.mark_price
        px = self.exchange.cache.price(self._instrument_id, PriceType.LAST)
        if px is None:
            return None
        dec: Decimal = px.as_decimal()
        return dec if dec > 0 else None

    def process(self, ts_now: int) -> None:
        if self.exchange is None:
            return
        while self._idx < len(self._schedule) and ts_now >= self._schedule[self._idx].ts_ns:
            event = self._schedule[self._idx]
            self._idx += 1
            signed_qty = self._current_signed_qty()
            if signed_qty == 0:
                continue
            mark_px = self._resolve_mark_price(event)
            if mark_px is None:
                continue
            # Positive funding rate: longs pay (-), shorts receive (+).
            adjustment = (-signed_qty * mark_px * event.rate).quantize(
                _USDT_QUANT, rounding=ROUND_HALF_UP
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

    def reset(self) -> None:
        self._idx = 0
        self.total_funding = Decimal("0")
        self.settlements.clear()

    def log_diagnostics(self, logger: Any) -> None:
        logger.info(
            f"FundingModule settlements={len(self.settlements)} "
            f"net_funding={self.total_funding} {self._quote_ccy}"
        )
