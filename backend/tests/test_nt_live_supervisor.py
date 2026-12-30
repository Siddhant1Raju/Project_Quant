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
from nt_engine.live_guard import attach_live_guards, validate_live_order, validate_live_order_list
from nt_engine.live_supervisor import LiveNodeSupervisor
from nt_engine.ws_bridge import RelayClient
from quant_engine.db.models import (
    AccountRow,
    Base,
    FillRow,
    Instrument,
    LiveStrategyRunRow,
    PythonScriptRow,
    RiskGuardConfigRow,
)
from quant_engine.execution.types import FillRecord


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

    # Zero reference price must be rejected (never bypass notional limits).
    with pytest.raises(RiskViolationError, match="reference price"):
        validate_live_order(
            sf,
            account_id="acc-live",
            script_id="sma_crossover",
            venue_symbol="BTCUSDT",
            display_symbol="BTCUSDT",
            side="BUY",
            qty=Decimal("1000"),
            reference_price=Decimal("0"),
            signed_position_qty=Decimal("0"),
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

    # Requesting stop on a terminal row must not flip status back to 'stopping'.
    assert sup.request_stop("run-1") is True
    with sf() as session:
        row = session.get(LiveStrategyRunRow, "run-1")
        assert row is not None
        assert row.status == "failed"


def test_attach_live_guards_handles_float_avg_px_enum_name_and_rpnl(tmp_path: Path) -> None:
    from datetime import UTC, datetime

    from nautilus_trader.model.enums import OrderSide, OrderType
    from sqlalchemy import select

    sf = _sqlite_sf()
    with sf() as session:
        session.add(
            Instrument(
                id="binance_futures:BTCUSDT",
                display_symbol="BTCUSDT-PERP",
                venue="binance_futures",
                venue_symbol="BTCUSDT",
                asset_class="crypto",
                base_asset="BTC",
                quote_asset="USDT",
                tick_size=Decimal("0.01"),
                step_size=Decimal("0.001"),
                min_notional=Decimal("10"),
                taker_fee_bps=Decimal("4"),
            )
        )
        session.commit()

    class _Dec:
        def __init__(self, v: str) -> None:
            self._v = Decimal(v)

        def as_decimal(self) -> Decimal:
            return self._v

    class _Pos:
        avg_px_open = 95000.5  # float, matching real Nautilus 1.231.0 Position.avg_px_open

    class _Cache:
        def position(self, _pid: object) -> _Pos:
            return _Pos()

    class _Strat:
        def __init__(self) -> None:
            self.cache = _Cache()
            self._instrument_id = "BTCUSDT-PERP.BINANCE"
            self.captured_fills: list[FillRecord] = []

        def on_bar(self, _bar: object) -> None:
            pass

        def on_order_filled(self, _ev: object) -> None:
            self.captured_fills.append(
                FillRecord(
                    fill_id=1,
                    venue_symbol="BTCUSDT",
                    side="SELL",
                    source="tp_hit",
                    time=datetime(2025, 1, 1, tzinfo=UTC),
                    raw_price=Decimal("95000.5"),
                    fill_price=Decimal("95000.5"),
                    qty=Decimal("0.1"),
                    notional=Decimal("9500.05"),
                    fee=Decimal("3.8"),
                    realized_pnl=Decimal("-125.00"),
                    position_qty_after=Decimal("0.1"),
                    avg_entry_after=Decimal("95000.5"),
                    cash_after=Decimal("9871.2"),
                    is_close=True,
                )
            )

        def submit_order(self, _o: object) -> None:
            pass

        def submit_order_list(self, _ol: object) -> None:
            pass

        def cancel_all_orders(self, _iid: object) -> None:
            pass

        def _signed_position_qty(self) -> Decimal:
            return Decimal("0.1")

        def _current_equity_and_cash(self) -> tuple[Decimal, Decimal]:
            return Decimal("9871.2"), Decimal("9871.2")

    class _Ev:
        position_id = "P-1"
        client_order_id = "O-TP-1"
        trade_id = "T-TP-1"
        order_side = OrderSide.SELL
        order_type = OrderType.LIMIT
        last_px = _Dec("95000.5")
        last_qty = _Dec("0.1")
        commission = _Dec("3.8")
        ts_event = 1_735_689_600_000_000_000

    class _NoopRelay(RelayClient):
        def __init__(self) -> None:
            self.events: list[tuple[str, dict[str, object]]] = []

        def publish(self, channel: str, payload: dict[str, object]) -> bool:
            self.events.append((channel, payload))
            return True

    strat = _Strat()
    relay = _NoopRelay()
    attach_live_guards(
        strat,
        session_factory=sf,
        relay=relay,
        account_id="acc-live",
        script_id="sma_crossover",
        instrument_db_id="binance_futures:BTCUSDT",
        venue_symbol="BTCUSDT",
        display_symbol="BTCUSDT-PERP",
        stop_file=tmp_path / "never.stop",
    )
    strat.on_order_filled(_Ev())

    with sf() as session:
        fill = session.execute(select(FillRow)).scalar_one()
        assert fill.source == "tp_hit"
        assert fill.realized_pnl == Decimal("-125.00000000")
    assert len(relay.events) == 3


def test_build_live_trading_node_loads_instrument_on_exec_and_data_clients(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from nautilus_trader.model.identifiers import InstrumentId

    from brokers.credentials import encrypt_credentials
    from nt_engine import live_node
    from quant_engine.db.models import BrokerCredentialRow

    sf = _sqlite_sf()
    with sf() as session:
        session.add(
            Instrument(
                id="binance_futures:BTCUSDT",
                display_symbol="BTCUSDT-PERP",
                venue="binance_futures",
                venue_symbol="BTCUSDT",
                asset_class="crypto",
                base_asset="BTC",
                quote_asset="USDT",
                tick_size=Decimal("0.10"),
                step_size=Decimal("0.0001"),
                min_notional=Decimal("50"),
                taker_fee_bps=Decimal("4"),
            )
        )
        enc_payload, key_id = encrypt_credentials("k", "s")
        session.add(
            BrokerCredentialRow(
                id="cred-1",
                venue="binance_futures",
                label="test",
                encrypted_payload=enc_payload,
                key_id=key_id,
            )
        )
        session.commit()

    captured: dict[str, object] = {}

    class _FakeTrader:
        def add_strategy(self, _s: object) -> None:
            pass

    class _FakeNode:
        def __init__(self, *, config: object) -> None:
            captured["config"] = config
            self.trader = _FakeTrader()

        def add_data_client_factory(self, _name: str, _factory: object) -> None:
            pass

        def add_exec_client_factory(self, _name: str, _factory: object) -> None:
            pass

        def build(self) -> None:
            pass

    monkeypatch.setattr(live_node, "TradingNode", _FakeNode)
    live_node.build_live_trading_node(sf, run_id="run-1", stop_file=tmp_path / "stop")
    cfg = captured["config"]
    expected = frozenset({InstrumentId.from_str("BTCUSDT-PERP.BINANCE")})
    assert cfg.data_clients["BINANCE"].instrument_provider.load_ids == expected  # type: ignore[attr-defined]
    assert cfg.exec_clients["BINANCE"].instrument_provider.load_ids == expected  # type: ignore[attr-defined]
