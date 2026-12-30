"""Phase 4A stock cash-dividend SimulationModule for NautilusTrader 1.231.0."""

from __future__ import annotations

import math
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, time
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from typing import Any

from nautilus_trader.backtest.modules import SimulationModule, SimulationModuleConfig
from nautilus_trader.model.data import Bar
from nautilus_trader.model.identifiers import InstrumentId
from nautilus_trader.model.objects import Currency, Money

from quant_engine.data.corporate_actions import DividendAction, load_corporate_actions

_NS_PER_SECOND = 1_000_000_000


@dataclass(frozen=True)
class DividendEvent:
    """Single ex-date cash dividend event."""

    ts_ns: int
    amount_per_share: Decimal


@dataclass(frozen=True)
class DividendSettlement:
    """Recorded dividend credit emitted by DividendModule."""

    ts_ns: int
    qty: Decimal
    amount_per_share: Decimal
    cash_adjustment: Decimal


def load_dividend_schedule(
    dividends: Sequence[DividendAction],
    *,
    start_ts_ns: int | None = None,
    end_ts_ns: int | None = None,
) -> tuple[DividendEvent, ...]:
    """Convert DividendAction records into sorted ex-date UTC nanosecond events."""
    by_ts: dict[int, Decimal] = {}
    for div in dividends:
        if not math.isfinite(div.amount) or div.amount <= 0.0:
            continue
        ts_ns = int(
            datetime.combine(div.ex_date, time.min, tzinfo=UTC).timestamp() * _NS_PER_SECOND
        )
        if start_ts_ns is not None and ts_ns < start_ts_ns:
            continue
        if end_ts_ns is not None and ts_ns > end_ts_ns:
            continue
        by_ts[ts_ns] = by_ts.get(ts_ns, Decimal("0")) + Decimal(str(div.amount))
    return tuple(DividendEvent(ts_ns=ts, amount_per_share=by_ts[ts]) for ts in sorted(by_ts))


def load_symbol_dividends(
    data_dir: Path, symbol: str, *, venue: str | None = None
) -> list[DividendAction]:
    """Load persisted DividendAction list for symbol (empty if none stored)."""
    _splits, dividends = load_corporate_actions(data_dir, symbol, venue=venue)
    return dividends


def build_dividend_module(
    dividends: Sequence[DividendAction],
    *,
    instrument_id: InstrumentId,
    quote_currency: str,
    start_ts_ns: int,
    end_ts_ns: int,
) -> DividendModule | None:
    """Return a DividendModule if any positive ex-date dividends fall in the window."""
    schedule = load_dividend_schedule(dividends, start_ts_ns=start_ts_ns, end_ts_ns=end_ts_ns)
    if not schedule:
        return None
    return DividendModule(
        DividendModuleConfig(),
        instrument_id=instrument_id,
        quote_currency=quote_currency,
        schedule=schedule,
    )


class DividendModuleConfig(SimulationModuleConfig):  # type: ignore[misc]
    """Empty config required by SimulationModule base class."""


class DividendModule(SimulationModule):  # type: ignore[misc]
    """Credits cash dividends for held long equity shares inside pre_process(Bar).

    Uses ``quote_currency.precision`` (e.g. USD/INR precision 2) and runs before
    ``Strategy.on_bar`` so dividend cash is immediately reflected in equity and sizing.
    """

    def __init__(
        self,
        config: DividendModuleConfig,
        *,
        instrument_id: InstrumentId,
        quote_currency: str,
        schedule: tuple[DividendEvent, ...],
    ) -> None:
        super().__init__(config)
        self._instrument_id = instrument_id
        self._quote_ccy = Currency.from_str(quote_currency.upper())
        self._quantum = Decimal(1).scaleb(-self._quote_ccy.precision)
        self._schedule = schedule
        self._idx = 0
        self.total_dividends = Decimal("0")
        self.settlements: list[DividendSettlement] = []

    def _current_long_qty(self) -> Decimal:
        positions = self.exchange.cache.positions_open(instrument_id=self._instrument_id)
        if not positions:
            return Decimal("0")
        total = Decimal("0")
        for pos in positions:
            sq = Decimal(str(pos.signed_qty))
            if sq > 0:
                total += sq
        return total

    def pre_process(self, data: Any) -> None:
        if self.exchange is None or not isinstance(data, Bar):
            return
        if data.bar_type.instrument_id != self._instrument_id:
            return
        ts_now = int(data.ts_event)
        while self._idx < len(self._schedule) and ts_now >= self._schedule[self._idx].ts_ns:
            event = self._schedule[self._idx]
            self._idx += 1
            qty = self._current_long_qty()
            if qty <= 0:
                continue
            credit = (qty * event.amount_per_share).quantize(self._quantum, rounding=ROUND_HALF_UP)
            if credit <= 0:
                continue
            self.exchange.adjust_account(Money(credit, self._quote_ccy))
            self.total_dividends += credit
            self.settlements.append(
                DividendSettlement(
                    ts_ns=event.ts_ns,
                    qty=qty,
                    amount_per_share=event.amount_per_share,
                    cash_adjustment=credit,
                )
            )

    def process(self, ts_now: int) -> None:
        _ = ts_now

    def reset(self) -> None:
        self._idx = 0
        self.total_dividends = Decimal("0")
        self.settlements.clear()

    def log_diagnostics(self, logger: Any) -> None:
        logger.info(
            f"DividendModule settlements={len(self.settlements)} "
            f"total_dividends={self.total_dividends} {self._quote_ccy}"
        )
