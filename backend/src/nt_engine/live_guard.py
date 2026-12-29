"""Pre-trade RiskGuard enforcement for NautilusTrader live strategies."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy.orm import Session, sessionmaker

from brokers.risk_guard import RiskViolationError, validate_pre_trade_risk
from nt_engine.persistence import (
    fill_to_dict,
    persist_order_filled,
    position_to_dict,
    sync_position_row,
)
from nt_engine.ws_bridge import RelayClient
from quant_engine.db.models import RiskGuardConfigRow
from quant_engine.db.session import session_scope


def is_kill_switch_active(session_factory: sessionmaker[Session], account_id: str) -> bool:
    """Return True when Postgres kill_switch_active is engaged for account_id."""
    with session_scope(session_factory) as session:
        cfg = session.get(RiskGuardConfigRow, account_id)
        return bool(cfg.kill_switch_active) if cfg is not None else False


def validate_live_order(
    session_factory: sessionmaker[Session],
    *,
    account_id: str,
    script_id: str,
    venue_symbol: str,
    display_symbol: str,
    side: str,
    qty: Decimal,
    reference_price: Decimal,
    signed_position_qty: Decimal,
    multiplier: Decimal = Decimal("1"),
) -> None:
    """Validate one live order using signed net position exposure (bidirectional=True)."""
    if reference_price <= 0:
        raise RiskViolationError("Invalid reference price (<= 0) blocked by live RiskGuard")
    current_signed_notional = signed_position_qty * reference_price * multiplier
    with session_scope(session_factory) as session:
        validate_pre_trade_risk(
            session,
            account_id=account_id,
            venue_symbol=venue_symbol,
            display_symbol=display_symbol,
            side=side,
            qty=qty,
            price=reference_price,
            current_position_notional=current_signed_notional,
            bidirectional=True,
            script_id=script_id,
            multiplier=multiplier,
        )


def validate_live_order_list(
    session_factory: sessionmaker[Session],
    orders: Iterable[Any],
    *,
    account_id: str,
    script_id: str,
    venue_symbol: str,
    display_symbol: str,
    reference_price: Decimal,
    signed_position_qty: Decimal,
    multiplier: Decimal = Decimal("1"),
) -> None:
    """Validate the entry leg (or every non-reduce-only leg) of a Nautilus OrderList."""
    order_seq = list(orders)
    if not order_seq:
        raise RiskViolationError("Empty order list blocked by live RiskGuard")
    checked = 0
    for order in order_seq:
        if bool(getattr(order, "is_reduce_only", False)):
            continue
        side_raw = getattr(order, "side", "")
        side_name = getattr(side_raw, "name", str(side_raw)).upper()
        side = "BUY" if side_name in ("BUY", "1") else "SELL"
        qty_raw = getattr(order, "quantity", Decimal("0"))
        qty = qty_raw.as_decimal() if hasattr(qty_raw, "as_decimal") else Decimal(str(qty_raw))
        validate_live_order(
            session_factory,
            account_id=account_id,
            script_id=script_id,
            venue_symbol=venue_symbol,
            display_symbol=display_symbol,
            side=side,
            qty=qty,
            reference_price=reference_price,
            signed_position_qty=signed_position_qty,
            multiplier=multiplier,
        )
        checked += 1
    if checked == 0:
        raise RiskViolationError("Order list has no validatable entry leg")


def attach_live_guards(
    strategy: Any,
    *,
    session_factory: sessionmaker[Session],
    relay: RelayClient,
    account_id: str,
    script_id: str,
    instrument_db_id: str,
    venue_symbol: str,
    display_symbol: str,
    stop_file: Path,
    multiplier: Decimal = Decimal("1"),
) -> None:
    """Wrap strategy submit/bar/fill hooks with RiskGuard, kill-switch & Postgres mirroring."""
    orig_on_bar = strategy.on_bar
    orig_on_order_filled = strategy.on_order_filled
    orig_submit_order = strategy.submit_order
    orig_submit_order_list = strategy.submit_order_list
    last_close = Decimal("0")

    def _guarded_submit(order: Any, *args: Any, **kwargs: Any) -> Any:
        side_raw = getattr(order, "side", "")
        side = "BUY" if getattr(side_raw, "name", str(side_raw)).upper() in ("BUY", "1") else "SELL"
        qty_raw = getattr(order, "quantity", Decimal("0"))
        qty = qty_raw.as_decimal() if hasattr(qty_raw, "as_decimal") else Decimal(str(qty_raw))
        validate_live_order(
            session_factory,
            account_id=account_id,
            script_id=script_id,
            venue_symbol=venue_symbol,
            display_symbol=display_symbol,
            side=side,
            qty=qty,
            reference_price=last_close,
            signed_position_qty=strategy._signed_position_qty(),
            multiplier=multiplier,
        )
        return orig_submit_order(order, *args, **kwargs)

    def _guarded_submit_list(order_list: Any, *args: Any, **kwargs: Any) -> Any:
        validate_live_order_list(
            session_factory,
            getattr(order_list, "orders", ()),
            account_id=account_id,
            script_id=script_id,
            venue_symbol=venue_symbol,
            display_symbol=display_symbol,
            reference_price=last_close,
            signed_position_qty=strategy._signed_position_qty(),
            multiplier=multiplier,
        )
        return orig_submit_order_list(order_list, *args, **kwargs)

    def _guarded_on_bar(bar: Any) -> None:
        nonlocal last_close
        last_close = bar.close.as_decimal()
        if stop_file.exists() or is_kill_switch_active(session_factory, account_id):
            strategy.cancel_all_orders(strategy._instrument_id)
            return
        orig_on_bar(bar)

    def _mirrored_on_fill(event: Any) -> None:
        orig_on_order_filled(event)
        pos = strategy.cache.position(event.position_id) if event.position_id is not None else None
        _eq, cash = strategy._current_equity_and_cash()
        side_raw = getattr(event, "order_side", "")
        side_name = getattr(side_raw, "name", str(side_raw)).upper()
        side = "BUY" if side_name in ("BUY", "1") else "SELL"
        order_type_raw = getattr(event, "order_type", "MARKET")
        order_type = getattr(order_type_raw, "name", str(order_type_raw)).upper()
        captured = strategy.captured_fills[-1] if strategy.captured_fills else None
        realized_pnl = captured.realized_pnl if captured is not None else Decimal("0")
        with session_scope(session_factory) as session:
            _o, fill, created = persist_order_filled(
                session,
                account_id=account_id,
                instrument_id=instrument_db_id,
                client_order_id=str(event.client_order_id),
                exchange_trade_id=str(event.trade_id),
                side=side,
                order_type=order_type,
                fill_price=event.last_px.as_decimal(),
                qty=event.last_qty.as_decimal(),
                fee=event.commission.as_decimal(),
                realized_pnl=realized_pnl,
                ts_event_ns=int(event.ts_event),
                cash_after=cash,
            )
            signed_qty = strategy._signed_position_qty()
            raw_avg = getattr(pos, "avg_px_open", None) if (pos and signed_qty != 0) else None
            avg_entry = (
                raw_avg.as_decimal()
                if (raw_avg is not None and hasattr(raw_avg, "as_decimal"))
                else (Decimal(str(raw_avg)) if raw_avg is not None else None)
            )
            pos_ev, pos_row = sync_position_row(
                session,
                account_id=account_id,
                instrument_id=instrument_db_id,
                signed_qty=signed_qty,
                avg_entry=avg_entry,
            )
            fill_payload = fill_to_dict(fill)
            pos_payload = position_to_dict(pos_row) if pos_row is not None else None
        if created:
            relay.publish(
                "orders", {"eventType": "OrderFilled", "accountId": account_id, **fill_payload}
            )
            relay.publish(
                "positions",
                {"eventType": pos_ev, "accountId": account_id, "position": pos_payload},
            )
            relay.publish(
                "account",
                {"eventType": "EquityUpdated", "accountId": account_id, "cash": float(cash)},
            )

    strategy.submit_order = _guarded_submit
    strategy.submit_order_list = _guarded_submit_list
    strategy.on_bar = _guarded_on_bar
    strategy.on_order_filled = _mirrored_on_fill
