"""Unit tests for Nautilus OrderFilled -> canonical FillRecord mapping (long & short)."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal

from nautilus_trader.model.enums import OrderSide, OrderType

from nt_engine.result_mapping import FillCaptureState, capture_fill_event, strip_perp_suffix
from quant_engine.metrics import compute_metrics


@dataclass
class _Sym:
    value: str


@dataclass
class _InstId:
    symbol: _Sym
    full: str

    def __str__(self) -> str:
        return self.full


@dataclass
class _Money:
    val: Decimal

    def as_decimal(self) -> Decimal:
        return self.val


@dataclass
class _FakeEvent:
    instrument_id: _InstId
    order_side: OrderSide
    order_type: OrderType
    last_px: Decimal
    last_qty: Decimal
    commission: _Money
    ts_event: int
    position_id: str


@dataclass
class _FakePosition:
    quantity: Decimal
    signed_qty: Decimal
    avg_px_open: Decimal
    realized_pnl: _Money


def test_strip_perp_suffix() -> None:
    assert strip_perp_suffix("BTCUSDT-PERP") == "BTCUSDT"
    assert strip_perp_suffix("BTCUSDT") == "BTCUSDT"


def test_short_roundtrip_sets_is_close_and_gross_realized_pnl() -> None:
    state = FillCaptureState()
    inst = _InstId(symbol=_Sym("BTCUSDT-PERP"), full="BTCUSDT-PERP.BINANCE")

    # Open short 1.0 @ 100, entry fee 0.04 (Nautilus embeds -0.04 in pos.realized_pnl).
    open_ev = _FakeEvent(
        instrument_id=inst,
        order_side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        last_px=Decimal("100"),
        last_qty=Decimal("1"),
        commission=_Money(Decimal("0.04")),
        ts_event=1_700_000_000_000_000_000,
        position_id="P-SHORT-1",
    )
    open_pos = _FakePosition(
        quantity=Decimal("1"),
        signed_qty=Decimal("-1"),
        avg_px_open=Decimal("100"),
        realized_pnl=_Money(Decimal("-0.04")),
    )
    f1 = capture_fill_event(state, open_ev, position=open_pos, cash_after=Decimal("9999.96"))
    assert f1.venue_symbol == "BTCUSDT"
    assert f1.side == "SELL"
    assert f1.is_close is False
    assert f1.realized_pnl == Decimal("0")
    assert f1.avg_entry_after == Decimal("100")

    # Close short via BUY 1.0 @ 90, exit fee 0.036.
    # Gross PnL = +10.00; Nautilus cumulative rpnl = 10 - 0.04 - 0.036 = 9.924.
    close_ev = _FakeEvent(
        instrument_id=inst,
        order_side=OrderSide.BUY,
        order_type=OrderType.LIMIT,
        last_px=Decimal("90"),
        last_qty=Decimal("1"),
        commission=_Money(Decimal("0.036")),
        ts_event=1_700_000_003_600_000_000,
        position_id="P-SHORT-1",
    )
    close_pos = _FakePosition(
        quantity=Decimal("0"),
        signed_qty=Decimal("0"),
        avg_px_open=Decimal("90"),
        realized_pnl=_Money(Decimal("9.924")),
    )
    f2 = capture_fill_event(state, close_ev, position=close_pos, cash_after=Decimal("10009.924"))
    assert f2.side == "BUY"
    assert f2.source == "tp_hit"
    assert f2.is_close is True
    assert f2.realized_pnl == Decimal("10.00")
    assert f2.position_qty_after == Decimal("0")
    assert f2.avg_entry_after is None

    # metrics.py must count exactly 1 closed trade (the BUY close), NOT the SELL open.
    metrics, _ = compute_metrics(
        [
            (f1.time, Decimal("10000"), Decimal("9999.96")),
            (f2.time, Decimal("10009.924"), Decimal("10009.924")),
        ],
        tuple(state.fills),
        Decimal("10000"),
    )
    assert metrics.closed_trades == 1
    assert metrics.win_rate_pct == 100.0


def test_single_fill_netting_reversal_computes_closed_leg_gross_pnl() -> None:
    state = FillCaptureState()
    inst = _InstId(symbol=_Sym("BTCUSDT-PERP"), full="BTCUSDT-PERP.BINANCE")

    # Open long 0.021 @ 93607.74, comm 1.96576254.
    open_ev = _FakeEvent(
        instrument_id=inst,
        order_side=OrderSide.BUY,
        order_type=OrderType.MARKET,
        last_px=Decimal("93607.74"),
        last_qty=Decimal("0.021"),
        commission=_Money(Decimal("1.96576254")),
        ts_event=1_700_000_000_000_000_000,
        position_id="P-NET-1",
    )
    open_pos = _FakePosition(
        quantity=Decimal("0.021"),
        signed_qty=Decimal("0.021"),
        avg_px_open=Decimal("93607.74"),
        realized_pnl=_Money(Decimal("-1.96576254")),
    )
    capture_fill_event(state, open_ev, position=open_pos, cash_after=Decimal("9998.03423746"))

    # Reverse long->short via SELL 0.042 @ 93838.04.
    # Nautilus resets pos.realized_pnl to -comm/2 (-1.97059884) under the same position_id.
    rev_ev = _FakeEvent(
        instrument_id=inst,
        order_side=OrderSide.SELL,
        order_type=OrderType.MARKET,
        last_px=Decimal("93838.04"),
        last_qty=Decimal("0.042"),
        commission=_Money(Decimal("3.94119768")),
        ts_event=1_700_000_003_600_000_000,
        position_id="P-NET-1",
    )
    rev_pos = _FakePosition(
        quantity=Decimal("0.021"),
        signed_qty=Decimal("-0.021"),
        avg_px_open=Decimal("93838.04"),
        realized_pnl=_Money(Decimal("-1.97059884")),
    )
    f_rev = capture_fill_event(state, rev_ev, position=rev_pos, cash_after=Decimal("9998.92933978"))
    assert f_rev.is_close is True
    expected_gross = (Decimal("93838.04") - Decimal("93607.74")) * Decimal("0.021")
    assert f_rev.realized_pnl == expected_gross
    assert f_rev.avg_entry_after == Decimal("93838.04")
