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
