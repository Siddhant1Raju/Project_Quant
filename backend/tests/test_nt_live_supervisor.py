"""Tests for LiveNodeSupervisor crash recovery and Nautilus RiskGuard fixes."""

from __future__ import annotations

import sys
import time
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from brokers.risk_guard import RiskViolationError, validate_pre_trade_risk
from nt_engine.live_guard import validate_live_order, validate_live_order_list
from nt_engine.live_supervisor import LiveNodeSupervisor
from quant_engine.db.models import (
    AccountRow,
    Base,
    LiveStrategyRunRow,
    PythonScriptRow,
    RiskGuardConfigRow,
)


def _sqlite_sf() -> sessionmaker:  # type: ignore[type-arg]
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine)
    with sf() as session:
        session.add(
            AccountRow(
                id="acc-live",
                label="Live",
                venue="binance_futures",
                quote_currency="USDT",
                initial_cash=Decimal("10000"),
                cash=Decimal("10000"),
                status="ACTIVE",
            )
        )
        session.add(
            RiskGuardConfigRow(
                account_id="acc-live",
                max_order_notional=Decimal("10000"),
                max_position_notional=Decimal("15000"),
                daily_drawdown_limit_pct=Decimal("5.0"),
                symbol_whitelist_json=[],
                kill_switch_active=False,
                allow_custom_scripts_live=True,  # Even if flipped True, custom scripts MUST fail.
            )
        )
        session.add(
            PythonScriptRow(
                id="sma_crossover",
                name="SMA Crossover",
                description="Built-in",
                mode="on_bar",
                source_code="# builtin",
                source_hash="a" * 64,
                is_builtin=True,
            )
        )
        session.add(
            PythonScriptRow(
                id="user_evil",
                name="User Script",
                description="Custom",
                mode="vectorized",
                source_code="# custom",
                source_hash="b" * 64,
                is_builtin=False,
            )
        )
        session.add(
            LiveStrategyRunRow(
                id="run-1",
                account_id="acc-live",
                script_id="sma_crossover",
                strategy_class="nt_engine.strategies.SmaCrossoverStrategy",
                venue="binance_futures",
                venue_symbol="BTCUSDT",
                params_json={},
                status="starting",
            )
        )
        session.commit()
    return sf


def test_risk_guard_blocks_custom_script_unconditionally_and_checks_shorts() -> None:
    sf = _sqlite_sf()
    # Custom script blocked even though allow_custom_scripts_live=True in DB.
    with sf() as session, pytest.raises(RiskViolationError, match="built-in only"):
        validate_pre_trade_risk(
            session,
            account_id="acc-live",
            venue_symbol="BTCUSDT",
            display_symbol="BTCUSDT",
            side="BUY",
            qty=Decimal("0.01"),
            price=Decimal("10000"),
            script_id="user_evil",
        )

    # Signed short exposure (-1.0 BTC * 10000 = -10000) + SELL 0.6 (6000) = abs(-16000) > 15000.
    with pytest.raises(RiskViolationError, match="max_position_notional"):
        validate_live_order(
            sf,
            account_id="acc-live",
            script_id="sma_crossover",
            venue_symbol="BTCUSDT",
            display_symbol="BTCUSDT",
            side="SELL",
            qty=Decimal("0.6"),
            reference_price=Decimal("10000"),
            signed_position_qty=Decimal("-1.0"),
        )

    # OrderList entry leg also validated (reduce-only legs skipped).
    class _FakeOrder:
        def __init__(self, side: str, qty: str, reduce_only: bool) -> None:
            self.side = side
            self.quantity = Decimal(qty)
            self.is_reduce_only = reduce_only

    with pytest.raises(RiskViolationError, match="max_position_notional"):
        validate_live_order_list(
            sf,
            [_FakeOrder("SELL", "0.6", False), _FakeOrder("BUY", "0.6", True)],
            account_id="acc-live",
            script_id="sma_crossover",
            venue_symbol="BTCUSDT",
            display_symbol="BTCUSDT",
            reference_price=Decimal("10000"),
            signed_position_qty=Decimal("-1.0"),
        )


def test_live_supervisor_start_sigkill_and_marks_failed(tmp_path: Path) -> None:
    sf = _sqlite_sf()
    sup = LiveNodeSupervisor(
        sf,
        run_dir=tmp_path,
        spawn_cmd=[sys.executable, "-c", "import time; time.sleep(30)"],
    )
    pid = sup.start("run-1")
    assert pid > 0
    assert sup.poll_health("run-1") is None

    sup.kill("run-1")
    time.sleep(0.05)
    assert sup.poll_health("run-1") == "failed"
    with sf() as session:
        row = session.get(LiveStrategyRunRow, "run-1")
        assert row is not None
        assert row.status == "failed"
        assert "unexpectedly" in (row.error_message or "")
