"""Shared Nautilus Strategy base capturing fills, bar-close equity, and sizing helpers."""

from __future__ import annotations

from datetime import datetime
from decimal import ROUND_DOWN, Decimal
from typing import Any

from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderType
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.objects import Currency, Quantity
from nautilus_trader.trading.config import StrategyConfig
from nautilus_trader.trading.strategy import Strategy

from nt_engine.result_mapping import FillCaptureState, capture_fill_event, ns_to_utc_datetime
from quant_engine.execution.types import FillRecord


class QuantBaseStrategy(Strategy):  # type: ignore[misc]
    """Base strategy capturing canonical FillRecords and mark-to-market equity curves."""

    def __init__(
        self,
        config: StrategyConfig,
        *,
        venue: Venue,
        instrument_id: InstrumentId,
        bar_type: BarType,
        quote_currency: str,
        size_precision: int,
        size_increment: Decimal,
        min_notional: Decimal,
        taker_fee_rate: Decimal,
        leverage: Decimal = Decimal("1"),
        multiplier: Decimal = Decimal("1"),
        slippage_rate: Decimal = Decimal("0"),
        tick_size: Decimal = Decimal("0"),
        params: dict[str, Any] | None = None,
    ) -> None:
        _ = params
        super().__init__(config)
        self._venue = venue
        self._instrument_id = instrument_id
        self._bar_type = bar_type
        self._quote_ccy = Currency.from_str(quote_currency.upper())
        self._size_prec = size_precision
        self._size_inc = size_increment
        self._min_notional = min_notional
        self._taker_fee_rate = taker_fee_rate
        self._leverage = leverage
        self._multiplier = multiplier
        self._slippage_rate = slippage_rate
        self._tick_size = tick_size

        self._fill_state = FillCaptureState()
        self.recorded_points: list[tuple[datetime, Decimal, Decimal]] = []
        self.signal_bar_indices: list[tuple[int, str]] = []
        self._bar_index = -1
        self._last_bar_ts: datetime | None = None
        self._last_bar_ts_init: int = -1
        self._submitted_on_last_bar = False

    @property
    def captured_fills(self) -> tuple[FillRecord, ...]:
        """All captured canonical FillRecords in event order."""
        return tuple(self._fill_state.fills)

    def _current_equity_and_cash(self) -> tuple[Decimal, Decimal]:
        acct = self.cache.account_for_venue(self._venue)
        cash = Decimal("0")
        if acct is not None:
            bal = acct.balance_total(self._quote_ccy)
            if bal is not None:
                cash = bal.as_decimal()
        eq_map = self.portfolio.equity(venue=self._venue)
        equity = eq_map[self._quote_ccy].as_decimal() if self._quote_ccy in eq_map else cash
        return equity, cash

    def _record_bar_equity(self, bar: Bar) -> None:
        ts = ns_to_utc_datetime(int(bar.ts_event))
        self._last_bar_ts = ts
        self._last_bar_ts_init = int(bar.ts_init)
        self._submitted_on_last_bar = False
        equity, cash = self._current_equity_and_cash()
        self.recorded_points.append((ts, equity, cash))

    def _calc_affordable_qty(self, price: Decimal, pct_cash: Decimal) -> Quantity | None:
        """Compute step-aligned quantity affordable with pct_cash, leverage, and taker fee."""
        if price <= 0 or pct_cash <= 0:
            return None
        acct = self.cache.account_for_venue(self._venue)
        if acct is None:
            return None
        free = acct.balance_free(self._quote_ccy)
        if free is None:
            return None
        budget = free.as_decimal() * self._leverage * pct_cash
        if self._slippage_rate > 0:
            slip_buf = self._slippage_rate
        elif self._tick_size > 0:
            slip_buf = self._tick_size / price
        elif pct_cash >= Decimal("1"):
            slip_buf = Decimal("0.0005")
        else:
            slip_buf = Decimal("0")
        cost_rate = self._taker_fee_rate + slip_buf
        denom = price * self._multiplier * (Decimal("1") + cost_rate * self._leverage)
        raw_qty = budget / denom
        if self._size_inc > 0:
            stepped = (raw_qty / self._size_inc).to_integral_value(rounding=ROUND_DOWN)
            qty_dec = stepped * self._size_inc
        else:
            qty_dec = raw_qty
        if qty_dec <= 0 or qty_dec * price * self._multiplier < self._min_notional:
            return None
        return Quantity(qty_dec, self._size_prec)

    def _signed_position_qty(self) -> Decimal:
        net: Decimal = self.portfolio.net_position(self._instrument_id)
        return net

    def on_start(self) -> None:
        self.subscribe_bars(self._bar_type)

    def on_order_filled(self, event: OrderFilled) -> None:
        pos = self.cache.position(event.position_id) if event.position_id is not None else None
        equity, cash = self._current_equity_and_cash()
        capture_fill_event(
            self._fill_state,
            event,
            position=pos,
            cash_after=cash,
            multiplier=self._multiplier,
        )
        # Only refresh latest bar-close point for MARKET orders submitted on that exact bar.
        # Intrabar SL/TP fills arrive before on_bar(bar_t) and must not overwrite bar t-1.
        if (
            self._submitted_on_last_bar
            and getattr(event, "order_type", None) == OrderType.MARKET
            and int(event.ts_event) == self._last_bar_ts_init
            and self.recorded_points
            and self._last_bar_ts is not None
        ):
            self.recorded_points[-1] = (self._last_bar_ts, equity, cash)

    def _note_signal(self, side: str) -> None:
        self._submitted_on_last_bar = True
        self.signal_bar_indices.append((self._bar_index, side))
        _unused: Any = None
        del _unused
