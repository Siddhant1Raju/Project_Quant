"""Direction-aware, idempotent Postgres persistence & DTO mappers for Nautilus live nodes."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from nt_engine.persistence_dtos import account_to_dict as account_to_dict
from nt_engine.persistence_dtos import fill_to_dict as fill_to_dict
from nt_engine.persistence_dtos import order_to_dict as order_to_dict
from nt_engine.persistence_dtos import position_to_dict as position_to_dict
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


def _find_fill(
    session: Session, account_id: str, instrument_id: str, exchange_trade_id: str
) -> FillRow | None:
    return session.execute(
        select(FillRow).where(
            FillRow.account_id == account_id,
            FillRow.instrument_id == instrument_id,
            FillRow.exchange_trade_id == exchange_trade_id,
        )
    ).scalar_one_or_none()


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
    """Idempotently upsert OrderRow and insert FillRow keyed by (acct, inst, trade_id)."""
    existing_fill = _find_fill(session, account_id, instrument_id, exchange_trade_id)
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
    try:
        with session.begin_nested():
            session.add(fill)
            session.flush()
    except IntegrityError:
        dup = _find_fill(session, account_id, instrument_id, exchange_trade_id)
        if dup is not None:
            return (session.get(OrderRow, dup.order_id) or order), dup, False
        raise

    if cash_after is not None:
        latest_ts = session.execute(
            select(func.max(FillRow.created_at)).where(FillRow.account_id == account_id)
        ).scalar_one_or_none()
        latest_utc = (
            latest_ts.replace(tzinfo=UTC)
            if (latest_ts is not None and latest_ts.tzinfo is None)
            else latest_ts
        )
        acct = session.get(AccountRow, account_id)
        if acct is not None and (latest_utc is None or occurred_at >= latest_utc):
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


def live_close_realized_pnl(
    session: Session,
    account_id: str,
    instrument_id: str,
    fill_side: str,
    fill_price: Decimal,
    qty: Decimal,
    multiplier: Decimal = Decimal("1"),
) -> Decimal:
    """Gross realized PnL for a live fill closing/reducing the stored DB position.

    Uses the persisted PositionRow (survives node restarts/reconciliations) instead of the
    strategy's in-memory FillCaptureState, which is empty after a restart and misclassified a
    restored position's closing fill as an entry (realized_pnl persisted as 0).
    """
    prior = session.execute(
        select(PositionRow).where(
            PositionRow.account_id == account_id,
            PositionRow.instrument_id == instrument_id,
        )
    ).scalar_one_or_none()
    if prior is None or prior.qty <= 0 or prior.avg_entry is None or prior.avg_entry <= 0:
        return Decimal("0")
    side, prior_side = fill_side.upper(), prior.side.upper()
    is_close = (side == "SELL" and prior_side == "LONG") or (
        side == "BUY" and prior_side == "SHORT"
    )
    if not is_close:
        return Decimal("0")
    closed_qty = min(qty, prior.qty)
    price_diff = (
        fill_price - prior.avg_entry if prior_side == "LONG" else prior.avg_entry - fill_price
    )
    return price_diff * closed_qty * multiplier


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
