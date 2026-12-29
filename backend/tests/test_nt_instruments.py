"""Unit tests for NautilusTrader instrument construction and trailing-zero normalization."""

from __future__ import annotations

from decimal import Decimal

import pytest
from nautilus_trader.model.instruments import CryptoPerpetual, CurrencyPair

from nt_engine.instruments import (
    SimpleInstrumentSpec,
    build_crypto_perpetual,
    build_crypto_spot,
    build_instrument_from_payload,
    strip_decimal_zeros,
)


def test_strip_decimal_zeros() -> None:
    assert strip_decimal_zeros("0.0100000000") == "0.01"
    assert strip_decimal_zeros("0.0000100000") == "0.00001"
    assert strip_decimal_zeros("1.0000000000") == "1"
    assert strip_decimal_zeros(Decimal("0.000")) == "0"


def test_build_crypto_perpetual_normalizes_precision_and_fees() -> None:
    spec = SimpleInstrumentSpec(
        venue="binance_futures",
        venue_symbol="BTCUSDT",
        display_symbol="BTCUSDT-PERP",
        base_asset="BTC",
        quote_asset="USDT",
        tick_size=Decimal("0.0100000000"),
        step_size=Decimal("0.0010000000"),
        min_notional=Decimal("10.00"),
        taker_fee_bps=Decimal("4"),
    )
    inst = build_crypto_perpetual(spec, margin_maint=Decimal("0.005"))
    assert isinstance(inst, CryptoPerpetual)
    assert str(inst.id) == "BTCUSDT-PERP.BINANCE"
    assert str(inst.raw_symbol) == "BTCUSDT"
    assert inst.price_precision == 2
    assert inst.size_precision == 3
    assert inst.taker_fee == Decimal("0.0004")
    assert inst.maker_fee == Decimal("0.0004")
    assert inst.margin_init == Decimal("1")
    assert inst.margin_maint == Decimal("0.005")


def test_build_crypto_spot_and_unsupported_venue() -> None:
    spec = SimpleInstrumentSpec(
        venue="binance_spot",
        venue_symbol="BTCUSDT",
        display_symbol="BTCUSD",
        base_asset="BTC",
        quote_asset="USDT",
        tick_size=Decimal("0.0100000000"),
        step_size=Decimal("0.0000100000"),
        min_notional=Decimal("10.00"),
        taker_fee_bps=Decimal("10"),
    )
    inst = build_crypto_spot(spec)
    assert isinstance(inst, CurrencyPair)
    assert str(inst.id) == "BTCUSDT.BINANCE"
    assert inst.price_precision == 2
    assert inst.size_precision == 5
    assert inst.taker_fee == Decimal("0.001")

    with pytest.raises(ValueError, match="unsupported venue"):
        build_instrument_from_payload(
            {
                "venue": "alpaca_stocks",
                "venue_symbol": "AAPL",
                "tick_size": "0.01",
                "step_size": "1",
                "min_notional": "1",
            }
        )
