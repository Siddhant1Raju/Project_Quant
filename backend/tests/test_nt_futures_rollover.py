"""Tests for Phase 4B FuturesContract, rollover stitching, CME Globex calendar, and multipliers."""

from __future__ import annotations

from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path

import polars as pl
import pytest
from nautilus_trader.model.enums import AssetClass
from nautilus_trader.model.instruments import FuturesContract
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from brokers.risk_guard import (
    RiskViolationError,
    compute_live_position_notional,
    validate_pre_trade_risk,
)
from nt_engine.instruments import build_futures_contract
from nt_engine.live_guard import attach_live_guards, validate_live_order_list
from nt_engine.rollover import (
    ContractRollEntry,
    active_contract_at,
    build_panama_adjusted_series,
    build_ratio_adjusted_series,
    check_live_roll_alert,
    resolve_roll_date,
)
from nt_engine.ws_bridge import RelayClient
from quant_engine.data.cme_calendar import cme_trading_date, is_cme_globex_open
from quant_engine.db.models import AccountRow, Base, PythonScriptRow, RiskGuardConfigRow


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
    assert gc.margin_init == Decimal("0.05")
    assert gc.margin_maint == Decimal("0.025")
    assert gc.to_dict(gc)["exchange"] == "COMEX"

    with pytest.raises(ValueError, match="activation_ns"):
        build_futures_contract(
            contract_code="GCZ25",
            exchange="COMEX",
            underlying="GC",
            asset_class="commodity",
            currency="USD",
            tick_size=Decimal("0.10"),
            multiplier=Decimal("100"),
            activation_ns=200,
            expiration_ns=100,
        )
    with pytest.raises(ValueError, match="lot_size"):
        build_futures_contract(
            contract_code="GCZ25",
            exchange="COMEX",
            underlying="GC",
            asset_class="commodity",
            currency="USD",
            tick_size=Decimal("0.10"),
            multiplier=Decimal("100"),
            lot_size=0,
            activation_ns=0,
            expiration_ns=100,
        )
    with pytest.raises(ValueError, match="margin_maint"):
        build_futures_contract(
            contract_code="GCZ25",
            exchange="COMEX",
            underlying="GC",
            asset_class="commodity",
            currency="USD",
            tick_size=Decimal("0.10"),
            multiplier=Decimal("100"),
            margin_init=Decimal("0.02"),
            margin_maint=Decimal("0.05"),
            activation_ns=0,
            expiration_ns=100,
        )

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

    # Case-insensitive alert lookup and distinct past-roll message.
    assert check_live_roll_alert(sched, "gcj25", date(2025, 3, 1), alert_days=5) is not None
    overdue = check_live_roll_alert(sched, "GCJ25", date(2025, 3, 10), alert_days=5)
    assert overdue is not None and "past roll date" in overdue.message

    # Front contract trades at 100->102 on Mar 1-2; next contract opens at 112 (+10 gap) on Mar 3.
    contracts = {
        "GCJ25": _contract_bars(
            [datetime(2025, 3, 1, tzinfo=UTC), datetime(2025, 3, 2, tzinfo=UTC)], [100.0, 102.0]
        ),
        "GCM25": _contract_bars(
            [datetime(2025, 3, 3, tzinfo=UTC), datetime(2025, 5, 28, tzinfo=UTC)], [112.0, 114.0]
        ),
    }
    panama = build_panama_adjusted_series(contracts, sched)
    # Final active contract GCM25 keeps bars past its own roll_date.
    assert panama["close"].to_list() == [110.0, 112.0, 112.0, 114.0]

    ratio = build_ratio_adjusted_series(contracts, sched)
    assert abs(float(ratio["close"][1]) - 112.0) < 1e-9
    assert abs(float(ratio["close"][1]) / float(ratio["close"][0]) - 102.0 / 100.0) < 1e-9

    # Missing middle contract does NOT bleed into the following contract's window.
    sched3 = [
        *sched,
        ContractRollEntry(
            "GCQ25",
            "GC",
            "COMEX",
            "commodity",
            date(2025, 7, 30),
            date(2025, 8, 27),
            date(2025, 7, 25),
            Decimal("100"),
        ),
    ]
    gcq_bars = _contract_bars(
        [datetime(2025, 4, 1, tzinfo=UTC), datetime(2025, 6, 1, tzinfo=UTC)], [120.0, 125.0]
    )
    stitched = build_panama_adjusted_series(
        {"GCJ25": contracts["GCJ25"], "GCQ25": gcq_bars}, sched3, max_roll_gap=None
    )
    assert stitched.filter(pl.col("contract_code") == "GCQ25")["close"].to_list() == [125.0]

    # Large roll gap raises instead of silently erasing market moves.
    gap_contracts = {
        "GCJ25": _contract_bars([datetime(2025, 3, 2, tzinfo=UTC)], [100.0]),
        "GCM25": _contract_bars([datetime(2025, 3, 20, tzinfo=UTC)], [150.0]),
    }
    with pytest.raises(ValueError, match="max_roll_gap"):
        build_panama_adjusted_series(gap_contracts, sched)

    # Naive timestamps and non-positive ratio prices are rejected explicitly.
    naive_df = contracts["GCJ25"].with_columns(pl.col("ts").dt.replace_time_zone(None))
    with pytest.raises(ValueError, match="timezone-aware UTC"):
        build_panama_adjusted_series({"GCJ25": naive_df}, sched)
    neg_contracts = {
        "GCJ25": _contract_bars([datetime(2025, 3, 2, tzinfo=UTC)], [-37.63]),
        "GCM25": _contract_bars([datetime(2025, 3, 3, tzinfo=UTC)], [10.0]),
    }
    with pytest.raises(ValueError, match="positive prices"):
        build_ratio_adjusted_series(neg_contracts, sched)


def test_cme_globex_calendar_sessions() -> None:
    # Sun 2025-03-02 17:30 ET (22:30 UTC) closed; 18:00 ET (23:00 UTC) open.
    assert is_cme_globex_open(datetime(2025, 3, 2, 22, 30, tzinfo=UTC)) is False
    assert is_cme_globex_open(datetime(2025, 3, 2, 23, 0, tzinfo=UTC)) is True
    assert cme_trading_date(datetime(2025, 3, 2, 23, 0, tzinfo=UTC)) == date(2025, 3, 3)
    # Daily Mon maintenance break 17:15 ET (22:15 UTC) closed.
    assert is_cme_globex_open(datetime(2025, 3, 3, 22, 15, tzinfo=UTC)) is False
    # Fri 17:00 ET (22:00 UTC) closed; Sat closed; Fri>=18:00 ET / Sat roll trade date to Mon.
    assert is_cme_globex_open(datetime(2025, 3, 7, 22, 0, tzinfo=UTC)) is False
    assert cme_trading_date(datetime(2025, 3, 7, 23, 0, tzinfo=UTC)) == date(2025, 3, 10)
    assert cme_trading_date(datetime(2025, 3, 8, 23, 0, tzinfo=UTC)) == date(2025, 3, 10)
    assert is_cme_globex_open(datetime(2025, 3, 8, 12, 0, tzinfo=UTC)) is False
    # NYE 18:00 ET closed for Jan 1; Christmas & New Year night 18:00 ET reopen.
    assert is_cme_globex_open(datetime(2025, 12, 25, 15, 0, tzinfo=UTC)) is False
    assert is_cme_globex_open(datetime(2025, 12, 25, 23, 0, tzinfo=UTC)) is True
    assert is_cme_globex_open(datetime(2025, 12, 31, 23, 0, tzinfo=UTC)) is False
    assert is_cme_globex_open(datetime(2026, 1, 1, 23, 0, tzinfo=UTC)) is True
    # Thanksgiving morning open, 14:00 ET halted, 18:00 ET reopened; Black Friday 14:00 ET closed.
    assert is_cme_globex_open(datetime(2025, 11, 27, 14, 0, tzinfo=UTC)) is True
    assert is_cme_globex_open(datetime(2025, 11, 27, 19, 0, tzinfo=UTC)) is False
    assert is_cme_globex_open(datetime(2025, 11, 27, 23, 0, tzinfo=UTC)) is True
    assert is_cme_globex_open(datetime(2025, 11, 28, 19, 0, tzinfo=UTC)) is False
    # 2027-12-31 morning stays open (never inherits 2028-01-01 observed).
    assert is_cme_globex_open(datetime(2027, 12, 31, 15, 0, tzinfo=UTC)) is True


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
        for bad_mult in (Decimal("0"), Decimal("-100")):
            with pytest.raises(RiskViolationError, match="multiplier"):
                validate_pre_trade_risk(
                    session,
                    account_id="fut-cme",
                    venue_symbol="GCZ25",
                    display_symbol="GCZ25",
                    side="BUY",
                    qty=Decimal("1"),
                    price=Decimal("2000"),
                    multiplier=bad_mult,
                )
            with pytest.raises(RiskViolationError, match="multiplier"):
                compute_live_position_notional(
                    session, "fut-cme", "GCZ25", Decimal("2000"), multiplier=bad_mult
                )

    fake_order = type("O", (), {"is_reduce_only": False, "side": "BUY", "quantity": Decimal("1")})()
    with pytest.raises(RiskViolationError, match="200000.00"):
        validate_live_order_list(
            sf,
            [fake_order],
            account_id="fut-cme",
            script_id="sma_crossover",
            venue_symbol="GCZ25",
            display_symbol="GCZ25",
            reference_price=Decimal("2000"),
            signed_position_qty=Decimal("0"),
            multiplier=Decimal("100"),
        )
    fake_bar = type(
        "B", (), {"close": type("P", (), {"as_decimal": staticmethod(lambda: Decimal("2000"))})()}
    )()
    strat = type(
        "S",
        (),
        {
            "_instrument_id": "GCZ25.COMEX",
            "_signed_position_qty": staticmethod(lambda: Decimal("0")),
            "cancel_all_orders": staticmethod(lambda _i: None),
            "on_bar": staticmethod(lambda _b: None),
            "on_order_filled": staticmethod(lambda _e: None),
            "submit_order": staticmethod(lambda _o: None),
            "submit_order_list": staticmethod(lambda _l: None),
        },
    )()
    attach_live_guards(
        strat,
        session_factory=sf,
        relay=RelayClient(),
        account_id="fut-cme",
        script_id="sma_crossover",
        instrument_db_id="ibkr:GCZ25",
        venue_symbol="GCZ25",
        display_symbol="GCZ25",
        stop_file=Path("/tmp/nonexistent-stop-flag-4b"),
        multiplier=Decimal("100"),
    )
    strat.on_bar(fake_bar)
    with pytest.raises(RiskViolationError, match="200000.00"):
        strat.submit_order(fake_order)
    with pytest.raises(RiskViolationError, match="200000.00"):
        strat.submit_order_list(type("L", (), {"orders": [fake_order]})())
