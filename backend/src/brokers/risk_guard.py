"""Pre-trade Risk Guard: notional caps, daily drawdown kill-switch, whitelist & script lock."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from quant_engine.db.models import (
    AccountRow,
    FillRow,
    LedgerEntryRow,
    LiveOrderReconciliationRow,
    PythonScriptRow,
    RiskGuardConfigRow,
)


class RiskViolationError(ValueError):
    """Raised when an order or strategy violates pre-trade Risk Guard rules."""


def default_risk_config_dict(account_id: str) -> dict[str, object]:
    """Read-only default RiskGuard DTO for accounts not yet persisted in DB."""
    return {
        "account_id": account_id,
        "max_order_notional": 10000.0,
        "max_position_notional": 25000.0,
        "daily_drawdown_limit_pct": 5.0,
        "symbol_whitelist": [],
        "kill_switch_active": False,
        "allow_custom_scripts_live": False,
        "updated_at": None,
    }


def read_risk_config_dict(session: Session, account_id: str) -> dict[str, object]:
    """Read RiskGuard DTO without FK-failing for missing accounts; commits if newly seeded."""
    existing = session.get(RiskGuardConfigRow, account_id)
    if existing is None and session.get(AccountRow, account_id) is None:
        return default_risk_config_dict(account_id)
    cfg = get_or_create_risk_config(session, account_id)
    if existing is None:
        session.commit()
        session.refresh(cfg)
    return {
        "account_id": cfg.account_id,
        "max_order_notional": float(cfg.max_order_notional),
        "max_position_notional": float(cfg.max_position_notional),
        "daily_drawdown_limit_pct": float(cfg.daily_drawdown_limit_pct),
        "symbol_whitelist": cfg.symbol_whitelist_json or [],
        "kill_switch_active": cfg.kill_switch_active,
        "allow_custom_scripts_live": cfg.allow_custom_scripts_live,
        "updated_at": cfg.updated_at.isoformat(),
    }


def get_or_create_risk_config(session: Session, account_id: str) -> RiskGuardConfigRow:
    cfg = session.get(RiskGuardConfigRow, account_id)
    if cfg is not None:
        return cfg
    if session.get(AccountRow, account_id) is None:
        from brokers.paper_state import DEFAULT_PAPER_ACCOUNT_ID, ensure_default_account

        if account_id == DEFAULT_PAPER_ACCOUNT_ID:
            ensure_default_account(session)
    cfg = RiskGuardConfigRow(
        account_id=account_id,
        max_order_notional=Decimal("10000"),
        max_position_notional=Decimal("25000"),
        daily_drawdown_limit_pct=Decimal("5.0"),
        symbol_whitelist_json=[],
        kill_switch_active=False,
        allow_custom_scripts_live=False,
    )
    session.add(cfg)
    session.flush()
    session.refresh(cfg)
    return cfg


def assert_live_script_allowed(session: Session, script_id: str) -> PythonScriptRow:
    """Enforce built-in/vetted strategies only in live trading mode."""
    row = session.get(PythonScriptRow, script_id)
    if row is None:
        raise RiskViolationError(f"Unknown strategy script '{script_id}'")
    if not row.is_builtin:
        raise RiskViolationError(
            f"Custom unvetted script '{script_id}' is blocked from live execution; built-in only"
        )
    return row


def compute_daily_drawdown_pct(session: Session, account_id: str) -> Decimal:
    """Compute today's UTC realized loss pct from closed-trade PnL/fees & funding/pnl entries."""
    account = session.get(AccountRow, account_id)
    if account is None or account.initial_cash <= Decimal("0"):
        return Decimal("0")
    day_start = datetime.now(tz=UTC).replace(hour=0, minute=0, second=0, microsecond=0)
    fill_rows = (
        session.execute(
            select(FillRow).where(
                FillRow.account_id == account_id,
                FillRow.created_at >= day_start,
            )
        )
        .scalars()
        .all()
    )
    ledger_rows = (
        session.execute(
            select(LedgerEntryRow).where(
                LedgerEntryRow.account_id == account_id,
                LedgerEntryRow.created_at >= day_start,
                LedgerEntryRow.kind.in_(("pnl", "funding")),
            )
        )
        .scalars()
        .all()
    )
    realized_net = sum((f.realized_pnl - f.fee for f in fill_rows), start=Decimal("0"))
    realized_net += sum((r.amount for r in ledger_rows), start=Decimal("0"))
    if realized_net >= Decimal("0"):
        return Decimal("0")
    return (abs(realized_net) / account.initial_cash) * Decimal("100")


def compute_live_position_notional(
    session: Session,
    account_id: str,
    venue_symbol: str,
    reference_price: Decimal,
    multiplier: Decimal = Decimal("1"),
    *,
    signed: bool = False,
) -> Decimal:
    """Sum net executed live exposure across reconciled orders for (account_id, venue_symbol)."""
    if multiplier <= Decimal("0"):
        raise RiskViolationError(f"Invalid contract multiplier ({multiplier})")
    rows = (
        session.execute(
            select(LiveOrderReconciliationRow).where(
                LiveOrderReconciliationRow.account_id == account_id,
                LiveOrderReconciliationRow.venue_symbol == venue_symbol,
                LiveOrderReconciliationRow.state == "reconciled",
            )
        )
        .scalars()
        .all()
    )
    net_qty = Decimal("0")
    for r in rows:
        net_qty += r.executed_qty if r.side == "BUY" else -r.executed_qty
    base_qty = net_qty if signed else abs(net_qty)
    return base_qty * reference_price * multiplier


def validate_pre_trade_risk(
    session: Session,
    *,
    account_id: str,
    venue_symbol: str,
    display_symbol: str,
    side: str,
    qty: Decimal,
    price: Decimal,
    current_position_notional: Decimal = Decimal("0"),
    bidirectional: bool = False,
    script_id: str | None = None,
    multiplier: Decimal = Decimal("1"),
    is_reduce_only: bool = False,
) -> RiskGuardConfigRow:
    """Validate pre-trade limits and trip kill-switch automatically on daily drawdown breach.

    ``current_position_notional`` must already include the contract ``multiplier``.
    """
    if multiplier <= Decimal("0"):
        raise RiskViolationError(f"Invalid contract multiplier ({multiplier})")
    if qty <= Decimal("0"):
        raise RiskViolationError(f"Invalid order quantity ({qty}); must be > 0")
    if price <= Decimal("0"):
        raise RiskViolationError(f"Invalid order price ({price}); must be > 0")
    cfg = get_or_create_risk_config(session, account_id)
    if cfg.kill_switch_active:
        raise RiskViolationError("Kill-switch is active; live order execution is halted")

    if script_id is not None:
        assert_live_script_allowed(session, script_id)

    if cfg.daily_drawdown_limit_pct > Decimal("0"):
        acct = session.get(AccountRow, account_id)
        if acct is None or acct.initial_cash <= Decimal("0"):
            raise RiskViolationError(
                f"Account '{account_id}' has initial_cash <= 0; "
                "seed starting equity before live trading so daily drawdown guard is active"
            )
    daily_dd_pct = compute_daily_drawdown_pct(session, account_id)
    if cfg.daily_drawdown_limit_pct > Decimal("0") and daily_dd_pct >= cfg.daily_drawdown_limit_pct:
        cfg.kill_switch_active = True
        session.commit()
        raise RiskViolationError(
            f"Daily drawdown {daily_dd_pct:.2f}% breached {cfg.daily_drawdown_limit_pct}% limit; "
            "kill-switch engaged"
        )

    whitelist = {s.strip().upper() for s in (cfg.symbol_whitelist_json or []) if s.strip()}
    if whitelist:
        if venue_symbol.upper() not in whitelist and display_symbol.upper() not in whitelist:
            raise RiskViolationError(
                f"Symbol '{venue_symbol}' is not in Risk Guard symbol whitelist"
            )

    order_notional = qty * price * multiplier
    if not is_reduce_only and order_notional > cfg.max_order_notional:
        raise RiskViolationError(
            f"Order notional {order_notional:.2f} exceeds limit {cfg.max_order_notional}"
        )

    if bidirectional:
        signed_delta = order_notional if side.upper() == "BUY" else -order_notional
        projected = abs(current_position_notional + signed_delta)
    else:
        projected = (
            current_position_notional + order_notional
            if side.upper() == "BUY"
            else max(Decimal("0"), current_position_notional - order_notional)
        )
    if projected > cfg.max_position_notional:
        raise RiskViolationError(
            f"Projected exposure {projected:.2f} exceeds max_position_notional "
            f"{cfg.max_position_notional}"
        )

    return cfg
