"""Backtest-only SignalReplayStrategy wrapping custom vectorized generate_signals outputs."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.trading.config import StrategyConfig

from nt_engine.strategies.base import QuantBaseStrategy


class SignalReplayConfig(StrategyConfig, frozen=True):
    """Configuration for SignalReplayStrategy (backtest-only)."""

    pct_cash: str = "1.0"


class SignalReplayStrategy(QuantBaseStrategy):
    """Replays precomputed bar-open-keyed signals causally inside Nautilus backtest engine."""

    def __init__(
        self,
        config: SignalReplayConfig,
        *,
        signal_map: dict[int, dict[str, Any]],
        venue: Venue,
        instrument_id: InstrumentId,
        bar_type: BarType,
        quote_currency: str,
        price_precision: int,
        size_precision: int,
        size_increment: Decimal,
        min_notional: Decimal,
        taker_fee_rate: Decimal,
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
        )
        self._signal_map = signal_map
        self._price_prec = price_precision
        cfg = params or {}
        self.pct_cash = Decimal(str(cfg.get("pct_cash", config.pct_cash)))
        self._pending_brackets: tuple[Decimal | None, Decimal | None] | None = None

    def on_bar(self, bar: Bar) -> None:
        self._bar_index += 1
        self._record_bar_equity(bar)

        row = self._signal_map.get(int(bar.ts_event))
        if row is None:
            return
        sig = int(row.get("signal", 0))
        signed_qty = self._signed_position_qty()
        price = bar.close.as_decimal()

        if sig == 1 and signed_qty == 0:
            qty = self._calc_affordable_qty(price, self.pct_cash)
            if qty is not None:
                sl = row.get("sl_price")
                tp = row.get("tp_price")
                if sl is not None or tp is not None:
                    self._pending_brackets = (
                        Decimal(str(sl)) if sl is not None else None,
                        Decimal(str(tp)) if tp is not None else None,
                    )
                self._note_signal("BUY")
                self.submit_order(
                    self.order_factory.market(self._instrument_id, OrderSide.BUY, qty)
                )
        elif sig == -1 and signed_qty > 0:
            self.cancel_all_orders(self._instrument_id)
            close_qty = Quantity(abs(signed_qty), self._size_prec)
            self._note_signal("SELL")
            self.submit_order(
                self.order_factory.market(self._instrument_id, OrderSide.SELL, close_qty)
            )

    def on_order_filled(self, event: Any) -> None:
        super().on_order_filled(event)
        # Attach SL/TP exits strictly post-fill (tp_post_only=False) so triggers match live book.
        if self._pending_brackets is not None and event.order_side == OrderSide.BUY:
            sl_dec, tp_dec = self._pending_brackets
            self._pending_brackets = None
            qty = event.last_qty
            if sl_dec is not None:
                self.submit_order(
                    self.order_factory.stop_market(
                        self._instrument_id,
                        OrderSide.SELL,
                        qty,
                        Price(sl_dec, self._price_prec),
                        reduce_only=True,
                    )
                )
            if tp_dec is not None:
                self.submit_order(
                    self.order_factory.limit(
                        self._instrument_id,
                        OrderSide.SELL,
                        qty,
                        Price(tp_dec, self._price_prec),
                        post_only=False,
                        reduce_only=True,
                    )
                )
