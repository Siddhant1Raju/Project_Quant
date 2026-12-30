"""Instrument construction from Project Quant DB rows or worker job payloads."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any, Protocol

from nautilus_trader.model.enums import AssetClass
from nautilus_trader.model.identifiers import InstrumentId, Symbol
from nautilus_trader.model.instruments import CryptoPerpetual, CurrencyPair, Equity, FuturesContract
from nautilus_trader.model.objects import Currency, Money, Price, Quantity

from nt_engine.venues import (
    assert_phase1_venue_supported,
    assert_yahoo_equity_asset_class,
    base_asset_for_payload,
    is_dated_futures_venue,
    is_equity_venue,
    is_futures_venue,
    quote_currency_for_payload,
    venue_to_nt,
)


class InstrumentRowLike(Protocol):
    """Minimal subset of ORM Instrument columns needed to construct Nautilus instruments."""

    @property
    def venue(self) -> str: ...
    @property
    def venue_symbol(self) -> str: ...
    @property
    def display_symbol(self) -> str: ...
    @property
    def base_asset(self) -> str: ...
    @property
    def quote_asset(self) -> str: ...
    @property
    def tick_size(self) -> Decimal: ...
    @property
    def step_size(self) -> Decimal: ...
    @property
    def min_notional(self) -> Decimal: ...
    @property
    def taker_fee_bps(self) -> Decimal: ...


@dataclass(frozen=True)
class SimpleInstrumentSpec:
    """Lightweight DTO satisfying InstrumentRowLike for payload-based runs."""

    venue: str
    venue_symbol: str
    display_symbol: str
    base_asset: str
    quote_asset: str
    tick_size: Decimal
    step_size: Decimal
    min_notional: Decimal
    taker_fee_bps: Decimal


def strip_decimal_zeros(raw: str | Decimal) -> str:
    """Normalize Postgres Numeric(20,10) strings so trailing zeros don't inflate precision."""
    dec = raw if isinstance(raw, Decimal) else Decimal(str(raw))
    if dec == 0:
        return "0"
    return format(dec.normalize(), "f")


def make_instrument_id(venue: str, venue_symbol: str) -> InstrumentId:
    """Build the canonical Nautilus InstrumentId for a repo venue + venue_symbol."""
    nt_venue = venue_to_nt(venue)
    sym = venue_symbol.strip().upper()
    if is_futures_venue(venue) and not sym.endswith("-PERP"):
        return InstrumentId.from_str(f"{sym}-PERP.{nt_venue}")
    return InstrumentId.from_str(f"{sym}.{nt_venue}")


def build_crypto_perpetual(
    inst: InstrumentRowLike,
    *,
    margin_maint: Decimal = Decimal("0.005"),
    ts_ns: int = 0,
) -> CryptoPerpetual:
    """Construct a linear USDT-margined CryptoPerpetual from an instrument spec."""
    instrument_id = make_instrument_id(inst.venue, inst.venue_symbol)
    taker_fee = Decimal(str(inst.taker_fee_bps)) / Decimal("10000")
    price_inc = Price.from_str(strip_decimal_zeros(inst.tick_size))
    size_inc = Quantity.from_str(strip_decimal_zeros(inst.step_size))
    quote_ccy = Currency.from_str(inst.quote_asset.upper())
    return CryptoPerpetual(
        instrument_id=instrument_id,
        raw_symbol=Symbol(inst.venue_symbol.upper()),
        base_currency=Currency.from_str(inst.base_asset.upper()),
        quote_currency=quote_ccy,
        settlement_currency=quote_ccy,
        is_inverse=False,
        price_precision=price_inc.precision,
        size_precision=size_inc.precision,
        price_increment=price_inc,
        size_increment=size_inc,
        ts_event=ts_ns,
        ts_init=ts_ns,
        multiplier=Quantity.from_int(1),
        min_notional=Money(Decimal(str(inst.min_notional)), quote_ccy),
        margin_init=Decimal("1"),
        margin_maint=margin_maint,
        maker_fee=taker_fee,
        taker_fee=taker_fee,
        info={"display_symbol": inst.display_symbol},
    )


def build_crypto_spot(
    inst: InstrumentRowLike,
    *,
    ts_ns: int = 0,
) -> CurrencyPair:
    """Construct a spot CurrencyPair from an instrument spec."""
    instrument_id = make_instrument_id(inst.venue, inst.venue_symbol)
    taker_fee = Decimal(str(inst.taker_fee_bps)) / Decimal("10000")
    price_inc = Price.from_str(strip_decimal_zeros(inst.tick_size))
    size_inc = Quantity.from_str(strip_decimal_zeros(inst.step_size))
    quote_ccy = Currency.from_str(inst.quote_asset.upper())
    return CurrencyPair(
        instrument_id=instrument_id,
        raw_symbol=Symbol(inst.venue_symbol.upper()),
        base_currency=Currency.from_str(inst.base_asset.upper()),
        quote_currency=quote_ccy,
        price_precision=price_inc.precision,
        size_precision=size_inc.precision,
        price_increment=price_inc,
        size_increment=size_inc,
        ts_event=ts_ns,
        ts_init=ts_ns,
        min_notional=Money(Decimal(str(inst.min_notional)), quote_ccy),
        maker_fee=taker_fee,
        taker_fee=taker_fee,
        info={"display_symbol": inst.display_symbol},
    )


def build_equity(
    inst: InstrumentRowLike,
    *,
    ts_ns: int = 0,
) -> Equity:
    """Construct a whole-share spot Equity instrument (USD/INR CASH account)."""
    instrument_id = make_instrument_id(inst.venue, inst.venue_symbol)
    price_inc = Price.from_str(strip_decimal_zeros(inst.tick_size))
    lot_dec = Decimal(strip_decimal_zeros(inst.step_size))
    lot_int = max(1, int(lot_dec)) if lot_dec >= 1 else 1
    taker_fee = Decimal(str(inst.taker_fee_bps)) / Decimal("10000")
    return Equity(
        instrument_id=instrument_id,
        raw_symbol=Symbol(inst.venue_symbol.upper()),
        currency=Currency.from_str(inst.quote_asset.upper()),
        price_precision=price_inc.precision,
        price_increment=price_inc,
        lot_size=Quantity.from_int(lot_int),
        maker_fee=taker_fee,
        taker_fee=taker_fee,
        ts_event=ts_ns,
        ts_init=ts_ns,
        info={"display_symbol": inst.display_symbol},
    )


def build_futures_contract(
    *,
    contract_code: str,
    exchange: str,
    underlying: str,
    asset_class: str,
    currency: str,
    tick_size: Decimal,
    multiplier: Decimal,
    activation_ns: int,
    expiration_ns: int,
    lot_size: int = 1,
    fee_bps: Decimal = Decimal("0"),
    margin_init: Decimal = Decimal("0.05"),
    margin_maint: Decimal = Decimal("0.025"),
    ts_ns: int = 0,
) -> FuturesContract:
    """Construct a concrete dated FuturesContract (FX or COMMODITY) for CME/COMEX/NYMEX."""
    ac_map = {"fx": AssetClass.FX, "commodity": AssetClass.COMMODITY}
    ac_key = asset_class.strip().lower()
    if ac_key not in ac_map:
        raise ValueError(f"Unsupported FuturesContract asset_class '{asset_class}'")
    if not multiplier.is_finite() or multiplier <= Decimal("0"):
        raise ValueError(f"multiplier must be finite and > 0, got {multiplier}")
    if isinstance(lot_size, bool) or lot_size < 1:
        raise ValueError(f"lot_size must be >= 1, got {lot_size}")
    if isinstance(activation_ns, bool) or isinstance(expiration_ns, bool):
        raise ValueError("activation_ns and expiration_ns must be integers, not bool")
    if activation_ns >= expiration_ns:
        raise ValueError(
            f"activation_ns ({activation_ns}) must be < expiration_ns ({expiration_ns})"
        )
    if (
        not margin_init.is_finite()
        or not margin_maint.is_finite()
        or margin_init <= Decimal("0")
        or margin_maint <= Decimal("0")
    ):
        raise ValueError("margin_init and margin_maint must be finite and > 0 for FuturesContract")
    if margin_maint > margin_init:
        raise ValueError(f"margin_maint ({margin_maint}) must be <= margin_init ({margin_init})")
    code = contract_code.strip().upper()
    exch = exchange.strip().upper()
    price_inc = Price.from_str(strip_decimal_zeros(tick_size))
    fee_rate = fee_bps / Decimal("10000")
    mult_qty = Quantity.from_str(strip_decimal_zeros(multiplier))
    return FuturesContract(
        instrument_id=InstrumentId.from_str(f"{code}.{exch}"),
        raw_symbol=Symbol(code),
        asset_class=ac_map[ac_key],
        currency=Currency.from_str(currency.strip().upper()),
        price_precision=price_inc.precision,
        price_increment=price_inc,
        multiplier=mult_qty,
        lot_size=Quantity.from_int(lot_size),
        underlying=underlying.strip().upper(),
        activation_ns=activation_ns,
        expiration_ns=expiration_ns,
        margin_init=margin_init,
        margin_maint=margin_maint,
        maker_fee=fee_rate,
        taker_fee=fee_rate,
        exchange=exch,
        ts_event=ts_ns,
        ts_init=ts_ns,
    )


def build_instrument_from_payload(
    payload: Mapping[str, Any],
    *,
    margin_maint: Decimal = Decimal("0.005"),
    ts_ns: int = 0,
) -> CryptoPerpetual | CurrencyPair | Equity | FuturesContract:
    """Build a Nautilus instrument from a worker job payload."""
    venue = str(payload["venue"])
    assert_phase1_venue_supported(venue)
    assert_yahoo_equity_asset_class(venue, payload.get("asset_class"))
    if is_dated_futures_venue(venue):
        if "expiration_ns" not in payload:
            raise ValueError(f"Dated futures payload for '{venue}' requires 'expiration_ns'")
        exp_raw, act_raw = payload["expiration_ns"], payload.get("activation_ns", 0)
        if isinstance(exp_raw, bool) or isinstance(act_raw, bool):
            raise ValueError("activation_ns and expiration_ns must be integers, not bool")
        step_dec = Decimal(strip_decimal_zeros(str(payload.get("step_size", "1"))))
        if not step_dec.is_finite() or step_dec < 1 or step_dec != int(step_dec):
            raise ValueError(f"Dated futures step_size must be a positive integer, got {step_dec}")
        raw_ac = payload.get("asset_class")
        ac = (
            str(raw_ac) if raw_ac is not None else ("fx" if venue.lower() == "cme" else "commodity")
        )
        code = str(payload["venue_symbol"])
        return build_futures_contract(
            contract_code=code,
            exchange=venue_to_nt(venue),
            underlying=str(payload.get("underlying") or payload.get("base_asset") or code[:2]),
            asset_class=ac,
            currency=quote_currency_for_payload(payload),
            tick_size=Decimal(str(payload["tick_size"])),
            multiplier=Decimal(str(payload.get("multiplier", "1"))),
            activation_ns=int(act_raw),
            expiration_ns=int(exp_raw),
            lot_size=int(step_dec),
            fee_bps=Decimal(str(payload.get("taker_fee_bps", "0"))),
            margin_init=Decimal(str(payload.get("margin_init", "0.05"))),
            margin_maint=Decimal(str(payload.get("margin_maint", "0.025"))),
            ts_ns=ts_ns,
        )
    spec = SimpleInstrumentSpec(
        venue=venue,
        venue_symbol=str(payload["venue_symbol"]),
        display_symbol=str(payload.get("display_symbol") or payload["venue_symbol"]),
        base_asset=base_asset_for_payload(payload),
        quote_asset=quote_currency_for_payload(payload),
        tick_size=Decimal(str(payload["tick_size"])),
        step_size=Decimal(str(payload["step_size"])),
        min_notional=Decimal(str(payload["min_notional"])),
        taker_fee_bps=Decimal(
            str(payload.get("taker_fee_bps", "0" if is_equity_venue(venue) else "10"))
        ),
    )
    if is_futures_venue(venue):
        return build_crypto_perpetual(spec, margin_maint=margin_maint, ts_ns=ts_ns)
    if is_equity_venue(venue):
        return build_equity(spec, ts_ns=ts_ns)
    return build_crypto_spot(spec, ts_ns=ts_ns)
