"""Dict/DTO mappers for Nautilus live Postgres mirror rows."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from quant_engine.db.models import AccountRow, FillRow, OrderRow, PositionRow


def account_to_dict(row: AccountRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "label": row.label,
        "venue": row.venue,
        "quote_currency": row.quote_currency,
        "initial_cash": float(row.initial_cash),
        "cash": float(row.cash),
        "status": row.status,
    }


def position_to_dict(
    row: PositionRow,
    *,
    mark_price: Decimal | None = None,
    leverage: Decimal = Decimal("1"),
    multiplier: Decimal = Decimal("1"),
) -> dict[str, Any]:
    entry = Decimal(row.avg_entry)
    qty = Decimal(row.qty)
    notional = entry * qty * multiplier
    margin = notional / leverage if leverage > 0 else notional
    upnl = Decimal("0")
    if mark_price is not None:
        delta = (mark_price - entry) if row.side == "LONG" else (entry - mark_price)
        upnl = delta * qty * multiplier
    return {
        "id": row.id,
        "account_id": row.account_id,
        "instrument_id": row.instrument_id,
        "side": row.side,
        "qty": float(qty),
        "avg_entry": float(entry),
        "margin": float(margin),
        "unrealized_pnl": float(upnl),
        "sl_price": float(row.sl_price) if row.sl_price is not None else None,
        "tp_price": float(row.tp_price) if row.tp_price is not None else None,
        "opened_at": row.opened_at.isoformat(),
    }


def order_to_dict(row: OrderRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "instrument_id": row.instrument_id,
        "client_order_id": row.client_order_id,
        "side": row.side,
        "order_type": row.order_type,
        "qty": float(row.qty),
        "price": float(row.price) if row.price is not None else None,
        "filled_qty": float(row.filled_qty),
        "avg_fill_price": float(row.avg_fill_price) if row.avg_fill_price is not None else None,
        "status": row.status,
        "updated_at": row.updated_at.isoformat(),
    }


def fill_to_dict(row: FillRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "order_id": row.order_id,
        "account_id": row.account_id,
        "instrument_id": row.instrument_id,
        "exchange_trade_id": row.exchange_trade_id,
        "side": row.side,
        "source": row.source,
        "fill_price": float(row.fill_price),
        "qty": float(row.qty),
        "notional": float(row.notional),
        "fee": float(row.fee),
        "realized_pnl": float(row.realized_pnl),
        "created_at": row.created_at.isoformat(),
    }
