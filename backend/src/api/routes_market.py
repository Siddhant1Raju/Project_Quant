"""Health, instruments, market candle reads, and search routes."""

from __future__ import annotations

from decimal import Decimal
from typing import Any

from fastapi import APIRouter, Query, Request
from sqlalchemy import or_, select, text
from sqlalchemy.orm import Session, sessionmaker

from api.market_cache import instrument_to_dict as _instrument_to_dict
from api.market_cache import resolve_instrument as resolve_instrument
from api.market_candle_query import query_candles_payload as _query_candles_payload
from api.routes_multi_asset_schemas import (
    CandleQueryBody,
    RegisterInstrumentBody,
    resolve_registration_spec,
)
from quant_engine.db.models import Instrument

router = APIRouter(prefix="/api", tags=["market"])


def _session_factory(request: Request) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    return factory


@router.get("/health")
def health(request: Request) -> dict[str, str]:
    factory = _session_factory(request)
    with factory() as session:
        session.execute(text("SELECT 1"))
    return {"status": "ok", "database": "ok"}


@router.get("/instruments")
def list_instruments(request: Request) -> list[dict[str, Any]]:
    factory = _session_factory(request)
    with factory() as session:
        rows = (
            session.execute(
                select(Instrument)
                .where(Instrument.is_active.is_(True))
                .order_by(Instrument.is_custom.asc(), Instrument.display_symbol.asc())
            )
            .scalars()
            .all()
        )
        return [_instrument_to_dict(r) for r in rows]


@router.get("/market/search")
def search_instruments(
    request: Request, q: str = Query(default="", max_length=32)
) -> list[dict[str, Any]]:
    factory = _session_factory(request)
    needle = f"%{q.strip().upper()}%"
    with factory() as session:
        stmt = select(Instrument).where(Instrument.is_active.is_(True))
        if q.strip():
            stmt = stmt.where(
                or_(
                    Instrument.display_symbol.ilike(needle),
                    Instrument.venue_symbol.ilike(needle),
                    Instrument.base_asset.ilike(needle),
                )
            )
        rows = session.execute(stmt.order_by(Instrument.display_symbol.asc())).scalars().all()
        return [_instrument_to_dict(r) for r in rows]


@router.get("/market/candles")
def get_market_candles(
    request: Request,
    symbol: str = Query(..., min_length=1, max_length=32),
    interval: str = Query(default="1m"),
    limit: int | None = Query(default=None, ge=1, le=50000),
    start_ms: int | None = Query(default=None),
    end_ms: int | None = Query(default=None),
    target_time_sec: int | None = Query(default=None),
    alpaca_feed: str = Query(default="iex"),
) -> dict[str, Any]:
    effective_end_ms = end_ms
    if effective_end_ms is None and target_time_sec is not None:
        effective_end_ms = target_time_sec * 1000
    return _query_candles_payload(
        request,
        symbol,
        interval,
        limit=limit,
        start_ms=start_ms,
        end_ms=effective_end_ms,
        alpaca_feed=alpaca_feed,
    )


@router.post("/market-data/candles/{symbol}")
def post_market_data_candles(
    symbol: str, body: CandleQueryBody, request: Request
) -> dict[str, Any]:
    effective_end_ms = body.to_ms
    if effective_end_ms is None and body.targetTime is not None:
        effective_end_ms = body.targetTime * 1000
    return _query_candles_payload(
        request,
        symbol,
        body.timeframe,
        limit=body.limit,
        start_ms=body.from_ms,
        end_ms=effective_end_ms,
        alpaca_feed=body.alpacaFeed,
    )


@router.post("/instruments/register")
def register_instrument(body: RegisterInstrumentBody, request: Request) -> dict[str, Any]:
    display_sym = body.symbol.strip().upper()
    venue, venue_sym, asset_class, base, quote_ccy, fee_bps, tz = resolve_registration_spec(
        display_sym,
        body.market,
        venue=body.venue,
        asset_class=body.assetClass,
        timezone=body.timezone,
    )
    inst_id = f"{venue}:{venue_sym}"
    factory = _session_factory(request)
    with factory() as session:
        existing = session.get(Instrument, inst_id)
        if existing is None:
            existing = Instrument(
                id=inst_id,
                display_symbol=display_sym,
                venue=venue,
                venue_symbol=venue_sym,
                asset_class=asset_class,
                base_asset=base,
                quote_asset=quote_ccy,
                tick_size=Decimal(str(body.tickSize)),
                step_size=Decimal("1" if asset_class == "equities" else "0.0001"),
                min_notional=Decimal("1.0" if asset_class != "crypto" else "10.0"),
                taker_fee_bps=fee_bps,
                timezone=tz,
                is_active=True,
                is_custom=True,
                extra_json={"displayName": body.displayName or display_sym, "market": body.market},
            )
            session.add(existing)
            session.commit()
            session.refresh(existing)
        return _instrument_to_dict(existing)


@router.get("/market-data/ticks/{symbol}")
def get_market_tick(symbol: str, request: Request) -> dict[str, Any] | None:
    hub = request.app.state.ws_hub
    tick: dict[str, Any] | None = hub.latest_tick(symbol)
    return tick
