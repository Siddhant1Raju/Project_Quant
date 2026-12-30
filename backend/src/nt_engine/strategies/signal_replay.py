"""Backtest-only SignalReplayStrategy wrapping custom vectorized generate_signals outputs."""

from __future__ import annotations

import math
from decimal import Decimal
from typing import Any

from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import OrderSide
from nautilus_trader.model.identifiers import InstrumentId, Venue
from nautilus_trader.model.objects import Price, Quantity
from nautilus_trader.trading.config import StrategyConfig

from nt_engine.strategies.base import QuantBaseStrategy


def _parse_finite_positive_decimal(raw: Any) -> Decimal | None:
    if raw is None or isinstance(raw, bool):
        return None
    try:
        as_float = float(raw)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(as_float) or as_float <= 0.0:
        return None
    dec = Decimal(str(raw))
    return dec if dec.is_finite() and dec > 0 else None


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
        leverage: Decimal = Decimal("1"),
        multiplier: Decimal = Decimal("1"),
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
        )
        self._signal_map = signal_map
        self._price_prec = price_precision
        cfg = params or {}
        self.pct_cash = Decimal(str(cfg.get("pct_cash", config.pct_cash)))
        self.allow_short = bool(cfg.get("allow_short", False))
        self._pending_brackets: tuple[Decimal | None, Decimal | None] | None = None

    def on_bar(self, bar: Bar) -> None:
        self._bar_index += 1
        self._record_bar_equity(bar)

        row = self._signal_map.get(int(bar.ts_event))
        if row is None:
            return
        sig_raw = row.get("signal")
        sig = 0 if sig_raw is None else int(sig_raw)
        signed_qty = self._signed_position_qty()
        price = bar.close.as_decimal()

        if sig == 1 and signed_qty < 0:
            self._pending_brackets = None
            self.cancel_all_orders(self._instrument_id)
            close_qty = Quantity(abs(signed_qty), self._size_prec)
            self._note_signal("BUY")
            self.submit_order(
                self.order_factory.market(self._instrument_id, OrderSide.BUY, close_qty)
            )
        elif sig == 1 and signed_qty == 0:
            qty = self._calc_affordable_qty(price, self.pct_cash)
            if qty is not None:
                self.cancel_all_orders(self._instrument_id)
                sl_dec = _parse_finite_positive_decimal(row.get("sl_price"))
                tp_dec = _parse_finite_positive_decimal(row.get("tp_price"))
                if sl_dec is not None or tp_dec is not None:
                    self._pending_brackets = (sl_dec, tp_dec)
                else:
                    self._pending_brackets = None
                self._note_signal("BUY")
                self.submit_order(
                    self.order_factory.market(self._instrument_id, OrderSide.BUY, qty)
                )
        elif sig == -1 and signed_qty > 0:
            self._pending_brackets = None
            self.cancel_all_orders(self._instrument_id)
            close_qty = Quantity(abs(signed_qty), self._size_prec)
            self._note_signal("SELL")
            self.submit_order(
                self.order_factory.market(self._instrument_id, OrderSide.SELL, close_qty)
            )
        elif sig == -1 and signed_qty == 0 and self.allow_short:
            qty = self._calc_affordable_qty(price, self.pct_cash)
            if qty is not None:
                self.cancel_all_orders(self._instrument_id)
                self._pending_brackets = None
                self._note_signal("SELL")
                self.submit_order(
                    self.order_factory.market(self._instrument_id, OrderSide.SELL, qty)
                )

    def on_order_filled(self, event: Any) -> None:
        super().on_order_filled(event)
        # When an exit closes the position flat, cancel any resting sibling SL/TP leg.
        if self._signed_position_qty() == 0:
            self.cancel_all_orders(self._instrument_id)
            self._pending_brackets = None
            return
        # Attach SL/TP exits strictly post-fill (tp_post_only=False) so triggers match live book.
        if self._pending_brackets is not None and event.order_side == OrderSide.BUY:
            sl_dec, tp_dec = self._pending_brackets
            self._pending_brackets = None
            self.cancel_all_orders(self._instrument_id)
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
