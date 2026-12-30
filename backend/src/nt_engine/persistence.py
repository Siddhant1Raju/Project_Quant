"""Direction-aware, idempotent Postgres persistence & DTO mappers for Nautilus live nodes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from nt_engine.result_mapping import ns_to_utc_datetime
from quant_engine.db.models import (
    AccountRow,
    FillRow,
    LedgerEntryRow,
    OrderRow,
    PositionRow,
)

_ORDER_NS = uuid.UUID("5f8b41c2-4370-4c9c-a709-2f43a512a101")
_FILL_NS = uuid.UUID("8d91e230-3c47-4f88-9f1a-6c2d7e81b202")
_LEDGER_NS = uuid.UUID("c13e0a44-52d1-4a77-b84c-9981f02a3303")
_POS_NS = uuid.UUID("2b77d901-8c34-49b2-a510-778e1b9c4404")

DEFAULT_LIVE_ACCOUNT_ID = "00000000-0000-0000-0000-000000000002"


def deterministic_order_id(account_id: str, client_order_id: str) -> str:
    return str(uuid.uuid5(_ORDER_NS, f"{account_id}:{client_order_id}"))


def deterministic_fill_id(
    exchange_trade_id: str,
    *,
    account_id: str = "",
    instrument_id: str = "",
) -> str:
    key = f"{account_id}:{instrument_id}:{exchange_trade_id}" if account_id else exchange_trade_id
    return str(uuid.uuid5(_FILL_NS, key))


def deterministic_position_id(account_id: str, instrument_id: str) -> str:
    return str(uuid.uuid5(_POS_NS, f"{account_id}:{instrument_id}"))


def _source_from_order_type(order_type: str) -> str:
    upper = order_type.upper()
    if upper == "LIMIT":
        return "tp_hit"
    if "STOP" in upper:
        return "sl_hit"
    return "live_tick"


def persist_order_filled(
    session: Session,
    *,
    account_id: str,
    instrument_id: str,
    client_order_id: str,
    exchange_trade_id: str,
    side: str,
    order_type: str,
    fill_price: Decimal,
    qty: Decimal,
    fee: Decimal,
    realized_pnl: Decimal,
    ts_event_ns: int,
    cash_after: Decimal | None = None,
    order_qty: Decimal | None = None,
) -> tuple[OrderRow, FillRow, bool]:
    """Idempotently upsert OrderRow and insert FillRow keyed by exchange_trade_id.

    Checks ``exchange_trade_id`` FIRST so duplicate replays never double-count
    ``order.filled_qty`` or corrupt ``avg_fill_price``.
    """
    existing_fill = session.execute(
        select(FillRow).where(
            FillRow.account_id == account_id,
            FillRow.instrument_id == instrument_id,
            FillRow.exchange_trade_id == exchange_trade_id,
        )
    ).scalar_one_or_none()
    if existing_fill is not None:
        existing_order = session.get(OrderRow, existing_fill.order_id)
        if existing_order is not None:
            return existing_order, existing_fill, False

    occurred_at = ns_to_utc_datetime(ts_event_ns)
    order_id = deterministic_order_id(account_id, client_order_id)
    order = session.execute(
        select(OrderRow).where(
            OrderRow.account_id == account_id,
            OrderRow.client_order_id == client_order_id,
        )
    ).scalar_one_or_none()
    if order is None:
        target_qty = order_qty if order_qty is not None else qty
        order = OrderRow(
            id=order_id,
            account_id=account_id,
            instrument_id=instrument_id,
            client_order_id=client_order_id,
            side=side.upper(),
            order_type=order_type.upper(),
            qty=target_qty,
            price=fill_price,
            status="FILLED" if qty >= target_qty else "PARTIALLY_FILLED",
            filled_qty=qty,
            avg_fill_price=fill_price,
            created_at=occurred_at,
        )
        session.add(order)
    else:
        total_filled = order.filled_qty + qty
        if total_filled > 0:
            prev_val = (order.avg_fill_price or fill_price) * order.filled_qty
            order.avg_fill_price = (prev_val + fill_price * qty) / total_filled
        order.filled_qty = total_filled
        order.qty = max(order.qty, order_qty or total_filled)
        order.status = "FILLED" if total_filled >= order.qty else "PARTIALLY_FILLED"
    session.flush()

    notional = fill_price * qty
    scoped_key = f"{account_id}:{instrument_id}:{exchange_trade_id}"
    fill = FillRow(
        id=deterministic_fill_id(
            exchange_trade_id, account_id=account_id, instrument_id=instrument_id
        ),
        order_id=order.id,
        account_id=account_id,
        instrument_id=instrument_id,
        exchange_trade_id=exchange_trade_id,
        side=side.upper(),
        source=_source_from_order_type(order_type),
        raw_price=fill_price,
        fill_price=fill_price,
        qty=qty,
        notional=notional,
        fee=fee,
        realized_pnl=realized_pnl,
        created_at=occurred_at,
    )
    session.add(fill)

    if cash_after is not None:
        acct = session.get(AccountRow, account_id)
        if acct is not None:
            acct.cash = cash_after
        net_delta = realized_pnl - fee
        ledger_kind = "fill_buy" if side.upper() == "BUY" else "fill_sell"
        ledger_id = str(uuid.uuid5(_LEDGER_NS, scoped_key))
        if session.get(LedgerEntryRow, ledger_id) is None:
            session.add(
                LedgerEntryRow(
                    id=ledger_id,
                    account_id=account_id,
                    fill_id=fill.id,
                    kind=ledger_kind,
                    amount=net_delta,
                    cash_after=cash_after,
                    created_at=occurred_at,
                )
            )
    session.flush()
    return order, fill, True


def sync_position_row(
    session: Session,
    *,
    account_id: str,
    instrument_id: str,
    signed_qty: Decimal,
    avg_entry: Decimal | None,
    opened_at: datetime | None = None,
) -> tuple[str, PositionRow | None]:
    """Mirror a Nautilus NETTING position (LONG/SHORT/FLAT) into Postgres PositionRow."""
    pos_id = deterministic_position_id(account_id, instrument_id)
    row = session.get(PositionRow, pos_id)
    if signed_qty == 0:
        if row is not None:
            session.delete(row)
            session.flush()
        return "PositionClosed", None

    side = "LONG" if signed_qty > 0 else "SHORT"
    qty = abs(signed_qty)
    entry = avg_entry if avg_entry is not None else Decimal("0")
    if row is None:
        row = PositionRow(
            id=pos_id,
            account_id=account_id,
            instrument_id=instrument_id,
            side=side,
            qty=qty,
            avg_entry=entry,
            opened_at=opened_at or datetime.now(tz=UTC),
        )
        session.add(row)
        session.flush()
        return "PositionOpened", row

    flipped = row.side != side
    row.side = side
    row.qty = qty
    row.avg_entry = entry
    if flipped:
        row.opened_at = opened_at or datetime.now(tz=UTC)
    session.flush()
    return ("PositionOpened" if flipped else "PositionUpdated"), row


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
