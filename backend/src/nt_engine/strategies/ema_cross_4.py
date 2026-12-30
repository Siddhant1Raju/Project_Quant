"""Built-in 4-EMA trend ribbon strategy using Nautilus ExponentialMovingAverage."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from nautilus_trader.indicators import ExponentialMovingAverage
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.objects import Quantity
from nautilus_trader.trading.config import StrategyConfig

from nt_engine.strategies.base import QuantBaseStrategy


class EmaCross4Config(StrategyConfig, frozen=True):
    """Configuration for 4-EMA alignment strategy."""

    ema1: int = 8
    ema2: int = 13
    ema3: int = 21
    ema4: int = 55
    pct_cash: str = "1.0"


class EmaCross4Strategy(QuantBaseStrategy):
    """Long when ema1 > ema2 > ema3 > ema4; exit when alignment breaks (ema1 < ema2)."""

    def __init__(
        self,
        config: EmaCross4Config,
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
        if bool(cfg.get("allow_short", False)):
            raise ValueError("ema_cross_4 does not support allow_short=True")
        p1 = int(cfg.get("ema1", config.ema1))
        p2 = int(cfg.get("ema2", config.ema2))
        p3 = int(cfg.get("ema3", config.ema3))
        p4 = int(cfg.get("ema4", config.ema4))
        if not (1 <= p1 < p2 < p3 < p4):
            raise ValueError(f"Require 1 <= ema1 < ema2 < ema3 < ema4, got {p1},{p2},{p3},{p4}")
        self.pct_cash = Decimal(str(cfg.get("pct_cash", config.pct_cash)))
        self._emas = [ExponentialMovingAverage(p) for p in (p1, p2, p3, p4)]

    def on_start(self) -> None:
        super().on_start()
        for ema in self._emas:
            self.register_indicator_for_bars(self._bar_type, ema)

    def on_bar(self, bar: Bar) -> None:
        self._bar_index += 1
        self._record_bar_equity(bar)
        if not all(ema.initialized for ema in self._emas):
            return

        v1, v2, v3, v4 = (ema.value for ema in self._emas)
        signed_qty = self._signed_position_qty()
        price = bar.close.as_decimal()

        if signed_qty == 0 and v1 > v2 > v3 > v4:
            qty = self._calc_affordable_qty(price, self.pct_cash)
            if qty is not None:
                self._note_signal("BUY")
                self.submit_order(
                    self.order_factory.market(self._instrument_id, OrderSide.BUY, qty)
                )
        elif signed_qty > 0 and v1 < v2:
            close_qty = Quantity(abs(signed_qty), self._size_prec)
            self._note_signal("SELL")
            self.submit_order(
                self.order_factory.market(self._instrument_id, OrderSide.SELL, close_qty)
            )
