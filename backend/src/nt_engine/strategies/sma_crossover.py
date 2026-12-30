"""Built-in event-driven SMA Crossover NautilusTrader strategy."""

from __future__ import annotations

from collections import deque
from decimal import Decimal
from typing import Any

from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.config import StrategyConfig

from nt_engine.strategies.base import QuantBaseStrategy


class SmaCrossoverConfig(StrategyConfig, frozen=True):
    """Configuration for SmaCrossoverStrategy."""

    fast: int = 10
    slow: int = 20
    pct_cash: str = "1.0"
    allow_short: bool = False


class SmaCrossoverStrategy(QuantBaseStrategy):
    """Causal SMA crossover matching legacy SmaCrossoverStrategy cross logic."""

    def __init__(
        self,
        config: SmaCrossoverConfig,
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
        super().__init__(
            config,
            venue=venue,
            instrument_id=instrument_id,
            bar_type=bar_type,
            quote_currency=quote_currency,
            size_precision=size_precision,
            size_increment=size_increment,
            min_notional=min_notional,
            taker_fee_rate=taker_fee_rate,
            leverage=leverage,
            multiplier=multiplier,
            slippage_rate=slippage_rate,
            tick_size=tick_size,
        )
        cfg = params or {}
        self.fast = int(cfg.get("fast", config.fast))
        self.slow = int(cfg.get("slow", config.slow))
        self.pct_cash = Decimal(str(cfg.get("pct_cash", config.pct_cash)))
        self.allow_short = bool(cfg.get("allow_short", config.allow_short))
        if self.fast < 1 or self.slow <= self.fast:
            raise ValueError(f"Require 1 <= fast < slow, got fast={self.fast}, slow={self.slow}")
        self._closes: deque[float] = deque(maxlen=self.slow + 1)

    def on_bar(self, bar: Bar) -> None:
        self._bar_index += 1
        self._closes.append(float(bar.close))
        self._record_bar_equity(bar)

        if len(self._closes) < self.slow + 1:
            return

        closes = list(self._closes)
        fast_now = sum(closes[-self.fast :]) / self.fast
        slow_now = sum(closes[-self.slow :]) / self.slow
        fast_prev = sum(closes[-(self.fast + 1) : -1]) / self.fast
        slow_prev = sum(closes[-(self.slow + 1) : -1]) / self.slow

        signed_qty = self._signed_position_qty()
        price = bar.close.as_decimal()

        if signed_qty == 0 and fast_prev <= slow_prev and fast_now > slow_now:
            qty = self._calc_affordable_qty(price, self.pct_cash)
            if qty is not None:
                self._note_signal("BUY")
                self.submit_order(
                    self.order_factory.market(self._instrument_id, OrderSide.BUY, qty)
                )
        elif signed_qty > 0 and fast_prev >= slow_prev and fast_now < slow_now:
            close_qty = Quantity(abs(signed_qty), self._size_prec)
            self._note_signal("SELL")
            self.submit_order(
                self.order_factory.market(self._instrument_id, OrderSide.SELL, close_qty)
            )
        elif (
            self.allow_short and signed_qty == 0 and fast_prev >= slow_prev and fast_now < slow_now
        ):
            qty = self._calc_affordable_qty(price, self.pct_cash)
            if qty is not None:
                self._note_signal("SELL")
                self.submit_order(
                    self.order_factory.market(self._instrument_id, OrderSide.SELL, qty)
                )
        elif self.allow_short and signed_qty < 0 and fast_prev <= slow_prev and fast_now > slow_now:
            close_qty = Quantity(abs(signed_qty), self._size_prec)
            self._note_signal("BUY")
            self.submit_order(
                self.order_factory.market(self._instrument_id, OrderSide.BUY, close_qty)
            )
