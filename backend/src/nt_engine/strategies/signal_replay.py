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


def _parse_signal_int(raw: Any) -> int:
    if raw is None or isinstance(raw, bool):
        return 0
    if isinstance(raw, int):
        return raw
    if isinstance(raw, float):
        return int(raw) if math.isfinite(raw) and raw.is_integer() else 0
    if isinstance(raw, str):
        text = raw.strip()
        if text.lstrip("+-").isdigit():
            return int(text)
    return 0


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
        self._signal_map = signal_map
        self._price_prec = price_precision
        cfg = params or {}
        self.pct_cash = Decimal(str(cfg.get("pct_cash", config.pct_cash)))
        self.allow_short = bool(cfg.get("allow_short", False))
        self._pending_brackets: tuple[OrderSide, Decimal | None, Decimal | None] | None = None

    def on_bar(self, bar: Bar) -> None:
        self._bar_index += 1
        self._record_bar_equity(bar)

        row = self._signal_map.get(int(bar.ts_event))
        if row is None:
            return
        sig = _parse_signal_int(row.get("signal"))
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
                self._pending_brackets = (
                    (OrderSide.SELL, sl_dec, tp_dec)
                    if (sl_dec is not None or tp_dec is not None)
                    else None
                )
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
                sl_dec = _parse_finite_positive_decimal(row.get("sl_price"))
                tp_dec = _parse_finite_positive_decimal(row.get("tp_price"))
                self._pending_brackets = (
                    (OrderSide.BUY, sl_dec, tp_dec)
                    if (sl_dec is not None or tp_dec is not None)
                    else None
                )
                self._note_signal("SELL")
                self.submit_order(
                    self.order_factory.market(self._instrument_id, OrderSide.SELL, qty)
                )

    def on_order_filled(self, event: Any) -> None:
        super().on_order_filled(event)
        signed_qty = self._signed_position_qty()
        if signed_qty == 0:
            self.cancel_all_orders(self._instrument_id)
            self._pending_brackets = None
            return
        if self._pending_brackets is None:
            return
        exit_side, sl_dec, tp_dec = self._pending_brackets
        expected_entry = OrderSide.BUY if exit_side == OrderSide.SELL else OrderSide.SELL
        if event.order_side != expected_entry:
            return
        parent = self.cache.order(event.client_order_id)
        fill_px = event.last_px.as_decimal()
        is_long = expected_entry == OrderSide.BUY
        sl_px = Price(sl_dec, self._price_prec) if sl_dec is not None else None
        tp_px = Price(tp_dec, self._price_prec) if tp_dec is not None else None
        sl_val = sl_px.as_decimal() if sl_px is not None else None
        tp_val = tp_px.as_decimal() if tp_px is not None else None
        valid_sl = sl_val is not None and (sl_val < fill_px if is_long else sl_val > fill_px)
        valid_tp = tp_val is not None and (tp_val > fill_px if is_long else tp_val < fill_px)
        qty = Quantity(abs(signed_qty), self._size_prec)

        # If price already breached stop, cancel still-working parent FIRST then flatten safely.
        if sl_val is not None and not valid_sl:
            self._pending_brackets = None
            self.cancel_all_orders(self._instrument_id)
            self.submit_order(
                self.order_factory.market(self._instrument_id, exit_side, qty, reduce_only=True)
            )
            return
        # Wait until parent entry order reaches terminal FILLED before submitting SL/TP brackets.
        if parent is not None and parent.leaves_qty.as_decimal() > 0:
            return
        self._pending_brackets = None
        for existing in list(self.cache.orders_open(instrument_id=self._instrument_id)):
            if existing.client_order_id != event.client_order_id:
                self.cancel_order(existing)
        if valid_sl and sl_px is not None:
            self.submit_order(
                self.order_factory.stop_market(
                    self._instrument_id, exit_side, qty, sl_px, reduce_only=True
                )
            )
        if self._signed_position_qty() == 0:
            return
        if valid_tp and tp_px is not None:
            self.submit_order(
                self.order_factory.limit(
                    self._instrument_id, exit_side, qty, tp_px, post_only=False, reduce_only=True
                )
            )
