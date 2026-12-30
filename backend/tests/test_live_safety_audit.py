"""Regression tests covering all cross-phase live safety, RiskGuard, and persistence fixes."""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from brokers.risk_guard import RiskViolationError, validate_pre_trade_risk
from nt_engine.live_guard import attach_live_guards, validate_live_order_list
from nt_engine.persistence import persist_order_filled, position_to_dict
from nt_engine.ws_bridge import RelayClient
from quant_engine.db.models import (
    AccountRow,
    Base,
    Instrument,
    PositionRow,
    PythonScriptRow,
    RiskGuardConfigRow,
)


def _sf() -> sessionmaker:  # type: ignore[type-arg]
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine)
    with sf() as s:
        s.add(
            AccountRow(
                id="acc-1",
                label="Live",
                venue="binance_futures",
                quote_currency="USDT",
                initial_cash=Decimal("10000"),
                cash=Decimal("10000"),
                status="ACTIVE",
            )
        )
        s.add(
            AccountRow(
                id="acc-zero",
                label="Unseeded",
                venue="binance_futures",
                quote_currency="USDT",
                initial_cash=Decimal("0"),
                cash=Decimal("0"),
                status="ACTIVE",
            )
        )
        for aid in ("acc-1", "acc-zero"):
            s.add(
                RiskGuardConfigRow(
                    account_id=aid,
                    max_order_notional=Decimal("1000"),
                    max_position_notional=Decimal("2000"),
                    daily_drawdown_limit_pct=Decimal("5.0"),
                    symbol_whitelist_json=[],
                    kill_switch_active=False,
                    allow_custom_scripts_live=False,
                )
            )
        s.add(
            PythonScriptRow(
                id="sma_crossover",
                name="SMA",
                description="Built-in",
                mode="on_bar",
                source_code="#",
                source_hash="a" * 64,
                is_builtin=True,
            )
        )
        for sym in ("BTCUSDT", "ETHUSDT"):
            s.add(
                Instrument(
                    id=f"binance_futures:{sym}",
                    venue="binance_futures",
                    venue_symbol=sym,
                    display_symbol=sym,
                    asset_class="crypto",
                    base_asset=sym[:-4],
                    quote_asset="USDT",
                    tick_size=Decimal("0.01"),
                    step_size=Decimal("0.001"),
                    min_notional=Decimal("5"),
                    taker_fee_bps=Decimal("4"),
                )
            )
        s.commit()
    return sf


def test_risk_guard_blocks_zero_initial_cash_and_non_positive_qty_price() -> None:
    sf = _sf()
    with sf() as s:
        with pytest.raises(RiskViolationError, match="initial_cash <= 0"):
            validate_pre_trade_risk(
                s,
                account_id="acc-zero",
                venue_symbol="BTCUSDT",
                display_symbol="BTCUSDT",
                side="BUY",
                qty=Decimal("0.01"),
                price=Decimal("50000"),
            )
        for bad_q, bad_p in (
            (Decimal("0"), Decimal("50000")),
            (Decimal("-0.01"), Decimal("50000")),
            (Decimal("0.01"), Decimal("0")),
            (Decimal("0.01"), Decimal("-10")),
        ):
            with pytest.raises(RiskViolationError):
                validate_pre_trade_risk(
                    s,
                    account_id="acc-1",
                    venue_symbol="BTCUSDT",
                    display_symbol="BTCUSDT",
                    side="BUY",
                    qty=bad_q,
                    price=bad_p,
                )


def test_order_list_accumulates_exposure_and_bounds_reduce_only() -> None:
    sf = _sf()
    leg = type("O", (), {"is_reduce_only": False, "side": "BUY", "quantity": Decimal("0.018")})()
    with pytest.raises(RiskViolationError, match="max_position_notional"):
        validate_live_order_list(
            sf,
            [leg, leg, leg],
            account_id="acc-1",
            script_id="sma_crossover",
            venue_symbol="BTCUSDT",
            display_symbol="BTCUSDT",
            reference_price=Decimal("50000"),
            signed_position_qty=Decimal("0"),
        )
    ro = type("O", (), {"is_reduce_only": True, "side": "SELL", "quantity": Decimal("100")})()
    with pytest.raises(RiskViolationError, match="Reduce-only"):
        validate_live_order_list(
            sf,
            [leg, ro],
            account_id="acc-1",
            script_id="sma_crossover",
            venue_symbol="BTCUSDT",
            display_symbol="BTCUSDT",
            reference_price=Decimal("50000"),
            signed_position_qty=Decimal("0"),
        )


def test_modify_order_limit_price_and_unknown_side_blocked() -> None:
    sf = _sf()

    def _noop_modify(
        _o: object,
        quantity: object = None,
        price: object = None,
        trigger_price: object = None,
        client_id: object = None,
        params: object = None,
    ) -> None:
        return None

    strat = type(
        "S",
        (),
        {
            "_instrument_id": "BTCUSDT-PERP.BINANCE",
            "_signed_position_qty": staticmethod(lambda: Decimal("0")),
            "cancel_all_orders": staticmethod(lambda _i: None),
            "on_bar": staticmethod(lambda _b: None),
            "on_order_filled": staticmethod(lambda _e: None),
            "submit_order": staticmethod(lambda _o: None),
            "submit_order_list": staticmethod(lambda _l: None),
            "modify_order": staticmethod(_noop_modify),
        },
    )()
    attach_live_guards(
        strat,
        session_factory=sf,
        relay=RelayClient(),
        account_id="acc-1",
        script_id="sma_crossover",
        instrument_db_id="binance_futures:BTCUSDT",
        venue_symbol="BTCUSDT",
        display_symbol="BTCUSDT",
        stop_file=Path("/tmp/nonexistent-stop-flag-audit"),
    )
    bar = type(
        "B", (), {"close": type("P", (), {"as_decimal": staticmethod(lambda: Decimal("50000"))})()}
    )()
    strat.on_bar(bar)
    # Aggressive LIMIT price ($500,000 * 0.01 = $5,000 > $1,000 limit) MUST reject.
    limit_ord = type(
        "O", (), {"side": "BUY", "quantity": Decimal("0.01"), "price": Decimal("500000")}
    )()
    with pytest.raises(RiskViolationError, match="Order notional"):
        strat.submit_order(limit_ord)
    # modify_order enlarging quantity MUST reject, and positional trigger_price MUST NOT crash.
    small_ord = type("O", (), {"side": "BUY", "quantity": Decimal("0.01"), "price": None})()
    with pytest.raises(RiskViolationError, match="Order notional"):
        strat.modify_order(small_ord, quantity=Decimal("1.0"), price=Decimal("50000"))
    # trigger_price bypass on StopMarketOrder submit & positional modify_order MUST reject.
    stop_ord = type(
        "O", (), {"side": "BUY", "quantity": Decimal("0.01"), "trigger_price": Decimal("500000")}
    )()
    with pytest.raises(RiskViolationError, match="Order notional"):
        strat.submit_order(stop_ord)
    with pytest.raises(RiskViolationError, match="Order notional"):
        strat.modify_order(small_ord, Decimal("0.01"), Decimal("49000"), Decimal("500000"))
    # Unrecognized side MUST fail closed.
    bad_ord = type("O", (), {"side": "BOGUS", "quantity": Decimal("0.01"), "price": None})()
    with pytest.raises(RiskViolationError, match="Unrecognized order side"):
        strat.submit_order(bad_ord)


def test_cross_instrument_trade_id_partial_fill_and_multiplier_dto() -> None:
    sf = _sf()
    with sf() as s:
        o_btc, _f1, c1 = persist_order_filled(
            s,
            account_id="acc-1",
            instrument_id="binance_futures:BTCUSDT",
            client_order_id="cid-btc",
            exchange_trade_id="t1",
            side="BUY",
            order_type="LIMIT",
            fill_price=Decimal("50000"),
            qty=Decimal("0.2"),
            fee=Decimal("1"),
            realized_pnl=Decimal("0"),
            ts_event_ns=1_740_000_000_000_000_000,
            order_qty=Decimal("1.0"),
        )
        o_eth, _f2, c2 = persist_order_filled(
            s,
            account_id="acc-1",
            instrument_id="binance_futures:ETHUSDT",
            client_order_id="cid-eth",
            exchange_trade_id="t1",
            side="BUY",
            order_type="MARKET",
            fill_price=Decimal("3000"),
            qty=Decimal("1.0"),
            fee=Decimal("1"),
            realized_pnl=Decimal("0"),
            ts_event_ns=1_740_000_000_000_000_000,
            order_qty=Decimal("1.0"),
        )
        s.commit()
        assert c1 is True and c2 is True
        assert o_btc.instrument_id != o_eth.instrument_id
        assert o_btc.status == "PARTIALLY_FILLED"
        assert o_eth.status == "FILLED"

    row = PositionRow(
        id="p1",
        account_id="acc-1",
        instrument_id="cme:ESH25",
        side="LONG",
        qty=Decimal("2"),
        avg_entry=Decimal("6000"),
        opened_at=datetime.now(tz=UTC),
    )
    dto = position_to_dict(row, mark_price=Decimal("6010"), multiplier=Decimal("50"))
    assert dto["unrealized_pnl"] == 1000.0
    assert dto["margin"] == 600000.0
