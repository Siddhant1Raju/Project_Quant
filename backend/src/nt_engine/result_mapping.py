"""Map NautilusTrader OrderFilled/Position events to canonical Project Quant FillRecord."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any, Literal

from nautilus_trader.model.enums import OrderSide, OrderType

from quant_engine.execution.types import ExecutionSource, FillRecord

_NS_PER_SECOND = 1_000_000_000


def strip_perp_suffix(symbol_value: str) -> str:
    """Strip '-PERP' so artifacts always use repo venue_symbol format (e.g. 'BTCUSDT')."""
    return symbol_value[:-5] if symbol_value.endswith("-PERP") else symbol_value


def ns_to_utc_datetime(ts_ns: int) -> datetime:
    """Convert epoch nanoseconds to a timezone-aware UTC datetime preserving ms precision."""
    seconds, rem_ns = divmod(int(ts_ns), _NS_PER_SECOND)
    micros = rem_ns // 1000
    return datetime.fromtimestamp(seconds, tz=UTC).replace(microsecond=micros)


def _side_str(order_side: Any) -> Literal["BUY", "SELL"]:
    if order_side == OrderSide.BUY or str(order_side) in ("BUY", "1"):
        return "BUY"
    if order_side == OrderSide.SELL or str(order_side) in ("SELL", "2"):
        return "SELL"
    name = getattr(order_side, "name", str(order_side)).upper()
    return "BUY" if name == "BUY" else "SELL"


def _source_from_order_type(order_type: Any) -> ExecutionSource:
    if order_type == OrderType.LIMIT:
        return "tp_hit"
    if order_type in (OrderType.STOP_MARKET, OrderType.STOP_LIMIT):
        return "sl_hit"
    name = getattr(order_type, "name", str(order_type)).upper()
    if name == "LIMIT":
        return "tp_hit"
    if "STOP" in name:
        return "sl_hit"
    return "bar_open"


def _to_decimal(val: Any) -> Decimal:
    if val is None:
        return Decimal("0")
    if isinstance(val, Decimal):
        return val
    if hasattr(val, "as_decimal"):
        res: Decimal = val.as_decimal()
        return res
    return Decimal(str(val))


@dataclass
class FillCaptureState:
    """Tracks per-instrument signed qty, avg entry, and cumulative realized PnL across fills."""

    fills: list[FillRecord] = field(default_factory=list)
    prior_signed_qty: dict[str, Decimal] = field(default_factory=dict)
    prior_avg_entry: dict[str, Decimal] = field(default_factory=dict)
    prior_position_rpnl: dict[str, Decimal] = field(default_factory=dict)


def capture_fill_event(
    state: FillCaptureState,
    event: Any,
    *,
    position: Any | None,
    cash_after: Decimal,
    multiplier: Decimal = Decimal("1"),
    source_override: ExecutionSource | None = None,
) -> FillRecord:
    """Convert one Nautilus OrderFilled event + post-fill Position snapshot into FillRecord.

    Normalizes ``realized_pnl`` to legacy FillCore semantics: ``0`` on entries and **gross**
    realized PnL (before exit fee) on closing fills, with explicit ``is_close`` set for both
    long closes (SELL) and short closes (BUY). Multiplies ``notional`` and NETTING reversal
    PnL by contract ``multiplier``.
    """
    inst_key = str(event.instrument_id)
    sym = strip_perp_suffix(str(event.instrument_id.symbol.value))
    side = _side_str(event.order_side)
    signed_fill_qty = _to_decimal(event.last_qty) * (
        Decimal("1") if side == "BUY" else Decimal("-1")
    )

    prev_signed = state.prior_signed_qty.get(inst_key, Decimal("0"))
    prev_avg_entry = state.prior_avg_entry.get(inst_key)
    is_close = (side == "BUY" and prev_signed < 0) or (side == "SELL" and prev_signed > 0)

    fill_price = _to_decimal(event.last_px)
    qty = _to_decimal(event.last_qty)
    notional = fill_price * qty * multiplier
    fee = _to_decimal(event.commission)

    pos_id_key = str(getattr(event, "position_id", None) or inst_key)
    prev_rpnl = state.prior_position_rpnl.get(pos_id_key, Decimal("0"))
    if position is not None:
        curr_rpnl = _to_decimal(getattr(position, "realized_pnl", None))
        delta_rpnl = curr_rpnl - prev_rpnl
        state.prior_position_rpnl[pos_id_key] = curr_rpnl
        pos_qty_after = abs(_to_decimal(getattr(position, "quantity", Decimal("0"))))
        avg_entry_raw = getattr(position, "avg_px_open", None)
        avg_entry_after = (
            _to_decimal(avg_entry_raw)
            if (pos_qty_after > 0 and avg_entry_raw is not None)
            else None
        )
        new_signed_raw = getattr(position, "signed_qty", None)
        if new_signed_raw is not None:
            new_signed = _to_decimal(new_signed_raw)
        else:
            new_signed = prev_signed + signed_fill_qty
    else:
        delta_rpnl = Decimal("0")
        new_signed = prev_signed + signed_fill_qty
        pos_qty_after = abs(new_signed)
        avg_entry_after = None

    is_reversal = is_close and (prev_signed * new_signed < 0)
    state.prior_signed_qty[inst_key] = new_signed
    if avg_entry_after is not None:
        state.prior_avg_entry[inst_key] = avg_entry_after
    else:
        state.prior_avg_entry.pop(inst_key, None)

    # Nautilus embeds entry/exit commissions inside position.realized_pnl, AND on a single-fill
    # NETTING reversal it resets position.realized_pnl to only the opening half of the commission.
    # Compute the closed leg directly on reversals; otherwise restore legacy gross PnL semantics.
    if is_reversal and prev_avg_entry is not None:
        closed_qty = abs(prev_signed)
        price_diff = (
            (fill_price - prev_avg_entry) if prev_signed > 0 else (prev_avg_entry - fill_price)
        )
        realized_pnl = price_diff * closed_qty * multiplier
    elif is_close:
        realized_pnl = delta_rpnl + fee
    else:
        realized_pnl = Decimal("0")

    source = source_override or _source_from_order_type(getattr(event, "order_type", None))
    record = FillRecord(
        fill_id=len(state.fills) + 1,
        venue_symbol=sym,
        side=side,
        source=source,
        time=ns_to_utc_datetime(int(event.ts_event)),
        raw_price=fill_price,
        fill_price=fill_price,
        qty=qty,
        notional=notional,
        fee=fee,
        realized_pnl=realized_pnl,
        position_qty_after=pos_qty_after,
        avg_entry_after=avg_entry_after,
        cash_after=cash_after,
        is_close=is_close,
    )
    state.fills.append(record)
    return record
