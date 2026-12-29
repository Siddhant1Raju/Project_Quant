"""Tests for Phase 4B FuturesContract, rollover stitching, CME Globex calendar, and multipliers."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal

import polars as pl
import pytest
from nautilus_trader.model.enums import AssetClass
from nautilus_trader.model.instruments import FuturesContract
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from brokers.risk_guard import RiskViolationError, validate_pre_trade_risk
from nt_engine.instruments import build_futures_contract
from nt_engine.rollover import (
    ContractRollEntry,
    active_contract_at,
    build_panama_adjusted_series,
    build_ratio_adjusted_series,
    check_live_roll_alert,
    resolve_roll_date,
)
from quant_engine.data.cme_calendar import cme_trading_date, is_cme_globex_open
from quant_engine.db.models import AccountRow, Base, RiskGuardConfigRow


def _contract_bars(ts_list: list[datetime], prices: list[float]) -> pl.DataFrame:
    return pl.DataFrame(
        {
            "ts": ts_list,
            "open": prices,
            "high": [p + 1.0 for p in prices],
            "low": [p - 1.0 for p in prices],
            "close": prices,
            "volume": [100.0] * len(prices),
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


def test_build_futures_contract_fx_and_commodity() -> None:
    gc = build_futures_contract(
        contract_code="GCZ25",
        exchange="COMEX",
        underlying="GC",
        asset_class="commodity",
        currency="USD",
        tick_size=Decimal("0.10"),
        multiplier=Decimal("100"),
        activation_ns=0,
        expiration_ns=1_767_139_200_000_000_000,
    )
    assert isinstance(gc, FuturesContract)
    assert str(gc.id) == "GCZ25.COMEX"
    assert gc.asset_class == AssetClass.COMMODITY
    assert gc.multiplier.as_decimal() == Decimal("100")

    eu = build_futures_contract(
        contract_code="6EZ25",
        exchange="CME",
        underlying="6E",
        asset_class="fx",
        currency="USD",
        tick_size=Decimal("0.00005"),
        multiplier=Decimal("125000"),
        activation_ns=0,
        expiration_ns=1_767_139_200_000_000_000,
    )
    assert eu.asset_class == AssetClass.FX
    assert eu.price_precision == 5
    assert eu.multiplier.as_decimal() == Decimal("125000")


def test_rollover_schedule_alerts_and_panama_ratio_stitching() -> None:
    roll1 = resolve_roll_date(date(2025, 3, 28), date(2025, 4, 28), days_before=5)
    assert roll1 == date(2025, 3, 23)

    sched = [
        ContractRollEntry(
            "GCJ25",
            "GC",
            "COMEX",
            "commodity",
            date(2025, 3, 28),
            date(2025, 4, 28),
            date(2025, 3, 3),
            Decimal("100"),
        ),
        ContractRollEntry(
            "GCM25",
            "GC",
            "COMEX",
            "commodity",
            date(2025, 5, 30),
            date(2025, 6, 26),
            date(2025, 5, 25),
            Decimal("100"),
        ),
    ]
    assert active_contract_at(sched, date(2025, 3, 1)) == sched[0]
    assert active_contract_at(sched, date(2025, 3, 3)) == sched[1]

    alert = check_live_roll_alert(sched, "GCJ25", date(2025, 3, 1), alert_days=5)
    assert alert is not None and alert.block_new_entries is True and alert.days_remaining == 2
    assert check_live_roll_alert(sched, "GCJ25", date(2025, 2, 1), alert_days=5) is None

    # Front contract trades at 100->102 on Mar 1-2; next contract opens at 112 (+10 gap) on Mar 3.
    contracts = {
        "GCJ25": _contract_bars(
            [datetime(2025, 3, 1, tzinfo=UTC), datetime(2025, 3, 2, tzinfo=UTC)], [100.0, 102.0]
        ),
        "GCM25": _contract_bars(
            [datetime(2025, 3, 3, tzinfo=UTC), datetime(2025, 3, 4, tzinfo=UTC)], [112.0, 114.0]
        ),
    }
    panama = build_panama_adjusted_series(contracts, sched)
    assert panama["close"].to_list() == [110.0, 112.0, 112.0, 114.0]

    ratio = build_ratio_adjusted_series(contracts, sched)
    assert abs(float(ratio["close"][1]) - 112.0) < 1e-9
    assert abs(float(ratio["close"][1]) / float(ratio["close"][0]) - 102.0 / 100.0) < 1e-9


def test_cme_globex_calendar_sessions() -> None:
    # Sun 2025-03-02 17:30 ET (22:30 UTC) closed; 18:00 ET (23:00 UTC) open.
    assert is_cme_globex_open(datetime(2025, 3, 2, 22, 30, tzinfo=UTC)) is False
    assert is_cme_globex_open(datetime(2025, 3, 2, 23, 0, tzinfo=UTC)) is True
    assert cme_trading_date(datetime(2025, 3, 2, 23, 0, tzinfo=UTC)) == date(2025, 3, 3)
    # Daily Mon maintenance break 17:15 ET (22:15 UTC) closed.
    assert is_cme_globex_open(datetime(2025, 3, 3, 22, 15, tzinfo=UTC)) is False
    # Fri 17:00 ET (22:00 UTC) closed; Sat closed; Christmas closed.
    assert is_cme_globex_open(datetime(2025, 3, 7, 22, 0, tzinfo=UTC)) is False
    assert is_cme_globex_open(datetime(2025, 3, 8, 12, 0, tzinfo=UTC)) is False
    assert is_cme_globex_open(datetime(2025, 12, 25, 15, 0, tzinfo=UTC)) is False


def test_risk_guard_enforces_futures_contract_multiplier() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine)
    with sf() as session:
        session.add(
            AccountRow(
                id="fut-cme",
                label="CME",
                venue="ibkr",
                quote_currency="USD",
                initial_cash=Decimal("50000"),
                cash=Decimal("50000"),
                status="ACTIVE",
            )
        )
        session.add(
            RiskGuardConfigRow(
                account_id="fut-cme",
                max_order_notional=Decimal("25000"),
                max_position_notional=Decimal("50000"),
                daily_drawdown_limit_pct=Decimal("5"),
                symbol_whitelist_json=[],
                kill_switch_active=False,
                allow_custom_scripts_live=False,
            )
        )
        session.commit()
        # 1 GC contract @ $2000 * multiplier 100 = $200,000 notional -> MUST reject.
        with pytest.raises(RiskViolationError, match="200000.00"):
            validate_pre_trade_risk(
                session,
                account_id="fut-cme",
                venue_symbol="GCZ25",
                display_symbol="GCZ25",
                side="BUY",
                qty=Decimal("1"),
                price=Decimal("2000"),
                multiplier=Decimal("100"),
            )
