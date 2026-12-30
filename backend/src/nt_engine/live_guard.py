"""Pre-trade RiskGuard enforcement for NautilusTrader live strategies."""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from brokers.risk_guard import RiskViolationError, validate_pre_trade_risk
from nt_engine.live_guard_helpers import cancel_non_reduce_only_orders, check_reduce_only_bounds
from nt_engine.live_guard_helpers import effective_order_price as _effective_order_price
from nt_engine.live_guard_helpers import parse_side as _parse_side
from nt_engine.live_guard_helpers import to_dec as _to_dec
from nt_engine.persistence import (
    fill_to_dict,
    live_close_realized_pnl,
    persist_order_filled,
    position_to_dict,
    sync_position_row,
)
from nt_engine.ws_bridge import RelayClient
from quant_engine.db.models import FillRow, RiskGuardConfigRow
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
    is_reduce_only: bool = False,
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
            is_reduce_only=is_reduce_only,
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
    """Validate all legs cumulatively (entries + bounded reduce-only exits)."""
    order_seq = list(orders)
    if not order_seq:
        raise RiskViolationError("Empty order list blocked by live RiskGuard")
    projected_qty, checked = signed_position_qty, 0
    for order in order_seq:
        side = _parse_side(getattr(order, "side", ""))
        qty = _to_dec(getattr(order, "quantity", Decimal("0")))
        if qty <= 0:
            raise RiskViolationError(f"Invalid order qty ({qty}) blocked by live RiskGuard")
        if bool(getattr(order, "is_reduce_only", False)):
            check_reduce_only_bounds(side, qty, projected_qty)
            continue
        validate_live_order(
            session_factory,
            account_id=account_id,
            script_id=script_id,
            venue_symbol=venue_symbol,
            display_symbol=display_symbol,
            side=side,
            qty=qty,
            reference_price=_effective_order_price(order, reference_price),
            signed_position_qty=projected_qty,
            multiplier=multiplier,
        )
        projected_qty += qty if side == "BUY" else -qty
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
    """Wrap strategy submit/modify/bar/fill hooks with RiskGuard, kill-switch & DB mirroring."""
    orig_on_bar = strategy.on_bar
    orig_on_order_filled = strategy.on_order_filled
    orig_submit_order = strategy.submit_order
    orig_submit_order_list = strategy.submit_order_list
    orig_modify_order = getattr(strategy, "modify_order", None)
    last_close = Decimal("0")

    def _guarded_submit(order: Any, *args: Any, **kwargs: Any) -> Any:
        side = _parse_side(getattr(order, "side", ""))
        qty = _to_dec(getattr(order, "quantity", Decimal("0")))
        eff_price = _effective_order_price(order, last_close)
        signed_pos = strategy._signed_position_qty()
        is_ro = bool(getattr(order, "is_reduce_only", False))
        if is_ro:
            check_reduce_only_bounds(side, qty, signed_pos, label="order")
        validate_live_order(
            session_factory,
            account_id=account_id,
            script_id=script_id,
            venue_symbol=venue_symbol,
            display_symbol=display_symbol,
            side=side,
            qty=qty,
            reference_price=eff_price,
            signed_position_qty=signed_pos,
            multiplier=multiplier,
            is_reduce_only=is_ro,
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

    def _guarded_modify(
        order: Any,
        quantity: Any = None,
        price: Any = None,
        trigger_price: Any = None,
        client_id: Any = None,
        params: Any = None,
    ) -> Any:
        side = _parse_side(getattr(order, "side", ""))
        new_qty = (
            _to_dec(quantity) if quantity is not None else _to_dec(getattr(order, "quantity", 0))
        )
        cands = [_effective_order_price(order, last_close)]
        for raw in (price, trigger_price):
            if raw is not None:
                cands.append(_to_dec(raw))
        eff_px = max((c for c in cands if c > 0), default=Decimal("0"))
        validate_live_order(
            session_factory,
            account_id=account_id,
            script_id=script_id,
            venue_symbol=venue_symbol,
            display_symbol=display_symbol,
            side=side,
            qty=new_qty,
            reference_price=eff_px,
            signed_position_qty=strategy._signed_position_qty(),
            multiplier=multiplier,
        )
        assert orig_modify_order is not None
        return orig_modify_order(
            order,
            quantity=quantity,
            price=price,
            trigger_price=trigger_price,
            client_id=client_id,
            params=params,
        )

    def _guarded_on_bar(bar: Any) -> None:
        nonlocal last_close
        last_close = bar.close.as_decimal()
        if stop_file.exists() or is_kill_switch_active(session_factory, account_id):
            cancel_non_reduce_only_orders(strategy)
            return
        orig_on_bar(bar)

    def _mirrored_on_fill(event: Any) -> None:
        trade_id = str(event.trade_id)
        with session_scope(session_factory) as session:
            seen = session.execute(
                select(FillRow.id).where(
                    FillRow.account_id == account_id,
                    FillRow.instrument_id == instrument_db_id,
                    FillRow.exchange_trade_id == trade_id,
                )
            ).scalar_one_or_none()
        if seen is not None:
            return
        orig_on_order_filled(event)
        pos = strategy.cache.position(event.position_id) if event.position_id is not None else None
        cache = getattr(strategy, "cache", None)
        ord_obj = (
            cache.order(event.client_order_id) if (cache and hasattr(cache, "order")) else None
        )
        parent_qty = _to_dec(getattr(ord_obj, "quantity", 0)) if ord_obj is not None else None
        _eq, cash = strategy._current_equity_and_cash()
        side = _parse_side(getattr(event, "order_side", ""))
        ot_raw = getattr(event, "order_type", "MARKET")
        order_type = getattr(ot_raw, "name", str(ot_raw)).upper()
        fill_px = event.last_px.as_decimal()
        fill_qty = event.last_qty.as_decimal()
        with session_scope(session_factory) as session:
            realized_pnl = live_close_realized_pnl(
                session, account_id, instrument_db_id, side, fill_px, fill_qty, multiplier
            )
            if realized_pnl == 0 and strategy.captured_fills:
                realized_pnl = strategy.captured_fills[-1].realized_pnl
            _o, fill, created = persist_order_filled(
                session,
                account_id=account_id,
                instrument_id=instrument_db_id,
                client_order_id=str(event.client_order_id),
                exchange_trade_id=trade_id,
                side=side,
                order_type=order_type,
                fill_price=fill_px,
                qty=fill_qty,
                fee=event.commission.as_decimal(),
                realized_pnl=realized_pnl,
                ts_event_ns=int(event.ts_event),
                cash_after=cash,
                order_qty=parent_qty,
            )
            if not created:
                return
            signed_qty = strategy._signed_position_qty()
            raw_avg = getattr(pos, "avg_px_open", None) if (pos and signed_qty != 0) else None
            avg_entry = _to_dec(raw_avg) if raw_avg is not None else None
            pos_ev, pos_row = sync_position_row(
                session,
                account_id=account_id,
                instrument_id=instrument_db_id,
                signed_qty=signed_qty,
                avg_entry=avg_entry,
            )
            fill_payload, pos_payload = (
                fill_to_dict(fill),
                (position_to_dict(pos_row, multiplier=multiplier) if pos_row else None),
            )
        relay.publish(
            "orders", {"eventType": "OrderFilled", "accountId": account_id, **fill_payload}
        )
        relay.publish(
            "positions", {"eventType": pos_ev, "accountId": account_id, "position": pos_payload}
        )
        relay.publish(
            "account", {"eventType": "EquityUpdated", "accountId": account_id, "cash": float(cash)}
        )

    strategy.submit_order = _guarded_submit
    strategy.submit_order_list = _guarded_submit_list
    if orig_modify_order is not None:
        strategy.modify_order = _guarded_modify
    strategy.on_bar = _guarded_on_bar
    strategy.on_order_filled = _mirrored_on_fill
