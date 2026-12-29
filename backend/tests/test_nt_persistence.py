"""Unit tests for direction-aware, idempotent Nautilus live Postgres persistence."""

from __future__ import annotations

from decimal import Decimal

from sqlalchemy import create_engine, select
from sqlalchemy.orm import sessionmaker

from nt_engine.persistence import (
    fill_to_dict,
    order_to_dict,
    persist_order_filled,
    position_to_dict,
    sync_position_row,
)
from quant_engine.db.models import AccountRow, Base, FillRow, Instrument, OrderRow, PositionRow


def _make_sqlite_sf() -> sessionmaker:  # type: ignore[type-arg]
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine)
    with sf() as session:
        session.add(
            AccountRow(
                id="live-1",
                label="Live Test",
                venue="binance_futures",
                quote_currency="USDT",
                initial_cash=Decimal("10000"),
                cash=Decimal("10000"),
                status="ACTIVE",
            )
        )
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
    return sf


def test_persist_order_filled_is_idempotent_and_direction_aware() -> None:
    sf = _make_sqlite_sf()
    with sf() as session:
        order1, fill1, created1 = persist_order_filled(
            session,
            account_id="live-1",
            instrument_id="binance_futures:BTCUSDT",
            client_order_id="O-SHORT-1",
            exchange_trade_id="T-9001",
            side="SELL",
            order_type="MARKET",
            fill_price=Decimal("95000"),
            qty=Decimal("0.1"),
            fee=Decimal("3.8"),
            realized_pnl=Decimal("0"),
            ts_event_ns=1_735_689_600_000_000_000,
            cash_after=Decimal("9996.2"),
        )
        # Replaying the exact same fill (crash-restart reconciliation) must be a no-op.
        order2, fill2, created2 = persist_order_filled(
            session,
            account_id="live-1",
            instrument_id="binance_futures:BTCUSDT",
            client_order_id="O-SHORT-1",
            exchange_trade_id="T-9001",
            side="SELL",
            order_type="MARKET",
            fill_price=Decimal("95000"),
            qty=Decimal("0.1"),
            fee=Decimal("3.8"),
            realized_pnl=Decimal("0"),
            ts_event_ns=1_735_689_600_000_000_000,
            cash_after=Decimal("9996.2"),
        )
        session.commit()
        assert created1 is True
        assert created2 is False
        assert order1.id == order2.id
        assert fill1.id == fill2.id
        assert order2.filled_qty == Decimal("0.1")
        assert order2.avg_fill_price == Decimal("95000")
        assert len(session.execute(select(OrderRow)).scalars().all()) == 1
        assert len(session.execute(select(FillRow)).scalars().all()) == 1
        assert order_to_dict(order1)["side"] == "SELL"
        assert fill_to_dict(fill1)["exchange_trade_id"] == "T-9001"


def test_partial_fills_and_replay_do_not_double_count() -> None:
    sf = _make_sqlite_sf()
    with sf() as session:
        persist_order_filled(
            session,
            account_id="live-1",
            instrument_id="binance_futures:BTCUSDT",
            client_order_id="O-PART-1",
            exchange_trade_id="T-P1",
            side="BUY",
            order_type="MARKET",
            fill_price=Decimal("100"),
            qty=Decimal("1"),
            fee=Decimal("0.04"),
            realized_pnl=Decimal("0"),
            ts_event_ns=1_735_689_600_000_000_000,
            order_qty=Decimal("2"),
        )
        o2, _, created2 = persist_order_filled(
            session,
            account_id="live-1",
            instrument_id="binance_futures:BTCUSDT",
            client_order_id="O-PART-1",
            exchange_trade_id="T-P2",
            side="BUY",
            order_type="MARKET",
            fill_price=Decimal("102"),
            qty=Decimal("1"),
            fee=Decimal("0.04"),
            realized_pnl=Decimal("0"),
            ts_event_ns=1_735_689_601_000_000_000,
            order_qty=Decimal("2"),
        )
        # Replaying T-P1 AFTER T-P2 must NOT mutate filled_qty or avg_fill_price.
        o_rep, _, created_rep = persist_order_filled(
            session,
            account_id="live-1",
            instrument_id="binance_futures:BTCUSDT",
            client_order_id="O-PART-1",
            exchange_trade_id="T-P1",
            side="BUY",
            order_type="MARKET",
            fill_price=Decimal("100"),
            qty=Decimal("1"),
            fee=Decimal("0.04"),
            realized_pnl=Decimal("0"),
            ts_event_ns=1_735_689_600_000_000_000,
        )
        session.commit()
        assert created2 is True
        assert created_rep is False
        assert o2.qty == Decimal("2")
        assert o_rep.filled_qty == Decimal("2")
        assert o_rep.avg_fill_price == Decimal("101")


def test_sync_position_row_tracks_short_pnl_margin_and_close() -> None:
    sf = _make_sqlite_sf()
    with sf() as session:
        ev1, row1 = sync_position_row(
            session,
            account_id="live-1",
            instrument_id="binance_futures:BTCUSDT",
            signed_qty=Decimal("-0.5"),
            avg_entry=Decimal("100000"),
        )
        session.commit()
        assert ev1 == "PositionOpened"
        assert row1 is not None
        dto = position_to_dict(row1, mark_price=Decimal("90000"), leverage=Decimal("5"))
        assert dto["side"] == "SHORT"
        assert dto["qty"] == 0.5
        assert dto["margin"] == 10000.0
        assert dto["unrealized_pnl"] == 5000.0

        ev2, row2 = sync_position_row(
            session,
            account_id="live-1",
            instrument_id="binance_futures:BTCUSDT",
            signed_qty=Decimal("0"),
            avg_entry=None,
        )
        session.commit()
        assert ev2 == "PositionClosed"
        assert row2 is None
        assert session.execute(select(PositionRow)).scalars().all() == []
