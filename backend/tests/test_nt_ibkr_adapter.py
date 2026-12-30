"""Unit tests for Phase 4C IBKR adapter guards, client_id allocator, and account isolation."""

from __future__ import annotations

import sys
import types
from decimal import Decimal

import pytest
from nautilus_trader.model.identifiers import InstrumentId
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from nt_engine.adapters.ibkr import (
    IBKR_LIVE_GATEWAY_PORT,
    IBKR_PAPER_GATEWAY_PORT,
    IBKR_PAPER_TWS_PORT,
    allocate_ibkr_client_id,
    build_ibkr_node_configs,
    ensure_ibkr_account_row,
    resolve_ibkr_connection,
    resolve_live_account_id,
)
from quant_engine.db.models import Base, LiveStrategyRunRow


def _sqlite_sf() -> sessionmaker:  # type: ignore[type-arg]
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine)


def test_resolve_ibkr_connection_defaults_paper_and_guards_ports() -> None:
    cfg = resolve_ibkr_connection({"account_code": "du123456"}, env_mode="paper")
    assert cfg.host == "127.0.0.1"
    assert cfg.port == IBKR_PAPER_GATEWAY_PORT
    assert cfg.client_id == 10
    assert cfg.account_code == "DU123456"
    assert cfg.mode == "paper"

    # Omitted mode MUST stay paper even when IBKR_MODE=live is set.
    still_paper = resolve_ibkr_connection({"account_code": "DU123456"}, env_mode="live")
    assert still_paper.mode == "paper" and still_paper.port == IBKR_PAPER_GATEWAY_PORT

    # Paper mode refuses live and non-standard ports unless explicitly overridden.
    with pytest.raises(ValueError, match="Refusing.*IBKR port"):
        resolve_ibkr_connection(
            {"account_code": "DU123456", "port": IBKR_LIVE_GATEWAY_PORT}, env_mode="paper"
        )
    with pytest.raises(ValueError, match="Refusing IBKR port"):
        resolve_ibkr_connection({"account_code": "DU123456", "port": 4003}, env_mode="paper")
    custom = resolve_ibkr_connection(
        {"account_code": "DU123456", "port": 4003}, env_mode="paper", allow_custom_port=True
    )
    assert custom.port == 4003

    # Live mode requires explicit IBKR_MODE=live opt-in and refuses paper ports.
    with pytest.raises(ValueError, match="IBKR_MODE=live"):
        resolve_ibkr_connection({"account_code": "U999999", "mode": "live"}, env_mode="paper")
    with pytest.raises(ValueError, match="Refusing IBKR port"):
        resolve_ibkr_connection(
            {"account_code": "U999999", "mode": "live", "port": IBKR_PAPER_TWS_PORT},
            env_mode="live",
        )
    live_cfg = resolve_ibkr_connection(
        {"account_code": "U999999", "mode": "live"}, env_mode="live", client_id=20
    )
    assert live_cfg.port == IBKR_LIVE_GATEWAY_PORT and live_cfg.client_id == 20
    assert resolve_ibkr_connection({"account_code": "DU1", "use_rth": "false"}).use_rth is False

    # Validation guards.
    for bad in (
        {"account_code": ""},
        {"account_code": None},
        {"account_code": "DU 123\nXYZ"},
        {"account_code": "DU1", "host": None},
        {"account_code": "DU1", "use_rth": "maybe"},
        {"account_code": "DU1", "client_id": 0},
        {"account_code": "DU1", "client_id": 10.5},
        {"account_code": "DU1", "client_id": 99999},
        {"account_code": "DU1", "client_id": True},
        {"account_code": "DU1", "port": None},
        {"account_code": "DU1", "port": 4002.5},
        {"account_code": "DU1", "port": True},
    ):
        with pytest.raises(ValueError):
            resolve_ibkr_connection(bad, env_mode="paper")


def test_account_isolation_and_client_id_allocator() -> None:
    assert resolve_live_account_id("ibkr", "du123") == "live:ibkr:DU123"
    assert resolve_live_account_id("binance_futures", "main") == "live:binance_futures:MAIN"
    assert resolve_live_account_id("ibkr", "du123") != resolve_live_account_id("ibkr", "u999")
    with pytest.raises(ValueError):
        resolve_live_account_id("ibkr:foo", "bar:baz")
    with pytest.raises(ValueError, match="64 chars"):
        resolve_live_account_id("ibkr", "A" * 60)

    sf = _sqlite_sf()
    with sf() as session:
        a1 = ensure_ibkr_account_row(session, account_code="du123", initial_cash=Decimal("50000"))
        session.commit()
        a2 = ensure_ibkr_account_row(session, account_code="du123")
        assert a1.id == a2.id == "live:ibkr:DU123"

        assert allocate_ibkr_client_id(session) == 10
        session.add(
            LiveStrategyRunRow(
                id="run-1",
                account_id=a1.id,
                script_id="sma_crossover",
                strategy_class="SmaCrossoverStrategy",
                venue="ibkr",
                venue_symbol="GCZ25",
                status="running",
                params_json={"ibkr_client_id": "12"},  # String ID inside band 10..19!
            )
        )
        session.add(
            LiveStrategyRunRow(
                id="run-2",
                account_id=a1.id,
                script_id="sma_crossover",
                strategy_class="SmaCrossoverStrategy",
                venue="ibkr",
                venue_symbol="6EZ25",
                status="stopped",  # Terminal run frees its slot.
                params_json={"ibkr_client_id": 20},
            )
        )
        session.commit()
        assert allocate_ibkr_client_id(session) == 20

        with pytest.raises(RuntimeError, match="No free IBKR client_id"):
            allocate_ibkr_client_id(session, start=10, stride=10, max_id=10)


def test_build_ibkr_node_configs_missing_extra_and_mocked(monkeypatch: pytest.MonkeyPatch) -> None:
    conn = resolve_ibkr_connection({"account_code": "DU123456"}, env_mode="paper")
    inst_id = InstrumentId.from_str("GCZ25.COMEX")
    # Empty startup inputs rejected before importing optional extra.
    with pytest.raises(ValueError, match="load_ids or load_contracts"):
        build_ibkr_node_configs(conn)
    # Default crypto-only env has no nautilus-ibapi -> actionable error.
    with pytest.raises(RuntimeError, match="--extra ibkr"):
        build_ibkr_node_configs(conn, load_ids=frozenset({inst_id}))

    # Verify exact config kwargs forwarded when optional module is present.
    captured: dict[str, object] = {}

    class FakeCfg:
        def __init__(self, **kwargs: object) -> None:
            self.kwargs = kwargs

    class FakeDataCfg(FakeCfg):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(**kwargs)
            captured["data"] = kwargs

    class FakeExecCfg(FakeCfg):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(**kwargs)
            captured["exec"] = kwargs

    class FakeProvCfg(FakeCfg):
        def __init__(self, **kwargs: object) -> None:
            super().__init__(**kwargs)
            captured["provider"] = kwargs

    fake_cfg_mod = types.ModuleType("nautilus_trader.adapters.interactive_brokers.config")
    fake_cfg_mod.InteractiveBrokersDataClientConfig = FakeDataCfg  # type: ignore[attr-defined]
    fake_cfg_mod.InteractiveBrokersExecClientConfig = FakeExecCfg  # type: ignore[attr-defined]
    fake_cfg_mod.InteractiveBrokersInstrumentProviderConfig = FakeProvCfg  # type: ignore[attr-defined]

    fake_fac_mod = types.ModuleType("nautilus_trader.adapters.interactive_brokers.factories")
    fake_fac_mod.InteractiveBrokersLiveDataClientFactory = object()  # type: ignore[attr-defined]
    fake_fac_mod.InteractiveBrokersLiveExecClientFactory = object()  # type: ignore[attr-defined]

    monkeypatch.setitem(
        sys.modules, "nautilus_trader.adapters.interactive_brokers.config", fake_cfg_mod
    )
    monkeypatch.setitem(
        sys.modules, "nautilus_trader.adapters.interactive_brokers.factories", fake_fac_mod
    )

    data_cfg, exec_cfg, data_fac, exec_fac = build_ibkr_node_configs(
        conn, load_ids=frozenset({inst_id})
    )
    assert data_fac is fake_fac_mod.InteractiveBrokersLiveDataClientFactory
    assert exec_fac is fake_fac_mod.InteractiveBrokersLiveExecClientFactory
    assert captured["provider"] == {"load_ids": frozenset({inst_id})}
    assert data_cfg.kwargs["ibg_port"] == IBKR_PAPER_GATEWAY_PORT
    assert exec_cfg.kwargs["account_id"] == "DU123456"
    assert exec_cfg.kwargs["ibg_client_id"] == 10
