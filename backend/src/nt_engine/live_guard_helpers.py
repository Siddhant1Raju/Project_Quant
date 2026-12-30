"""Shared pure parsing & price-extraction helpers for Nautilus live RiskGuard hooks."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from brokers.risk_guard import RiskViolationError


def parse_side(raw: Any) -> str:
    """Parse BUY/SELL from Nautilus enum or string; fail closed on unknown values."""
    name = getattr(raw, "name", str(raw)).upper()
    if name in ("BUY", "1"):
        return "BUY"
    if name in ("SELL", "2"):
        return "SELL"
    raise RiskViolationError(f"Unrecognized order side '{raw}' blocked by live RiskGuard")


def to_dec(raw: Any) -> Decimal:
    """Convert Nautilus Price/Quantity/float/str to Decimal."""
    return raw.as_decimal() if hasattr(raw, "as_decimal") else Decimal(str(raw))


def check_reduce_only_bounds(
    side: str, qty: Decimal, signed_pos: Decimal, *, label: str = "leg"
) -> None:
    """Ensure a reduce-only order shrinks an existing position without flipping direction."""
    ok_dir = (signed_pos > 0 and side == "SELL") or (signed_pos < 0 and side == "BUY")
    if signed_pos == 0 or not ok_dir or qty > abs(signed_pos):
        raise RiskViolationError(
            f"Reduce-only {label} ({side} {qty}) exceeds position {signed_pos}"
        )


def cancel_non_reduce_only_orders(strategy: Any) -> None:
    """Cancel open entry orders while keeping protective reduce-only SL/TP legs alive."""
    cache = getattr(strategy, "cache", None)
    if cache is not None and hasattr(cache, "orders_open"):
        for ord_obj in list(cache.orders_open(instrument_id=strategy._instrument_id)):
            if not bool(getattr(ord_obj, "is_reduce_only", False)):
                strategy.cancel_order(ord_obj)
    else:
        strategy.cancel_all_orders(strategy._instrument_id)


def effective_order_price(order: Any, fallback_price: Decimal) -> Decimal:
    """Return max positive price across fallback, order.price, and order.trigger_price."""
    candidates: list[Decimal] = [fallback_price] if fallback_price > 0 else []
    for attr in ("price", "trigger_price"):
        raw_px = getattr(order, attr, None)
        if raw_px is not None:
            px = to_dec(raw_px)
            if px > 0:
                candidates.append(px)
    return max(candidates) if candidates else fallback_price
