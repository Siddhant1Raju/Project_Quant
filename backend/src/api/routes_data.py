"""Local data coverage, multi-source download, inventory, and venue-scoped delete routes."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session, sessionmaker

from api.data_download_jobs import DownloadJobRegistry
from api.market_cache import resolve_instrument
from api.routes_data_delete import delete_dataset_payload, remove_custom_instrument_payload
from api.routes_data_inventory import build_data_coverage, build_data_inventory
from api.routes_data_preview import preview_local_dataset_payload
from quant_engine.data import (
    VENUE_BINANCE_SPOT,
    VENUE_DUKASCOPY,
    VENUE_YAHOO,
    iter_months,
    validate_month,
    validate_timeframe,
    validate_venue_symbol,
)
from quant_engine.data.contracts import VENUE_ALPACA_STOCKS
from quant_engine.data.dukascopy_data import DUKASCOPY_INTERVALS
from quant_engine.data.yahoo_writer import YAHOO_DOWNLOAD_INTERVALS

router = APIRouter(prefix="/api", tags=["data"])

MAX_BINANCE_MONTHS = 120
MAX_YAHOO_1D_MONTHS = 240
MAX_YAHOO_INTRADAY_MONTHS = 24
MAX_ALPACA_MONTHS = 120
MAX_DUKASCOPY_MONTHS = 24


class DownloadDataRequest(BaseModel):
    """Request to download historical candles for Binance Spot or Yahoo Finance (1d/1h)."""

    symbol: str = Field(..., min_length=1, max_length=32)
    interval: str = "1m"
    start_month: str = Field(..., min_length=7, max_length=7)
    end_month: str = Field(..., min_length=7, max_length=7)
    force: bool = False
    venue: str | None = None


def _session_factory(request: Request) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    return factory


def _data_dir(request: Request) -> Path:
    data_dir: Path = request.app.state.config.data_dir
    return data_dir


def _registry(request: Request) -> DownloadJobRegistry:
    registry: DownloadJobRegistry = request.app.state.download_jobs
    return registry


def _resolve_target_venue(
    request: Request, symbol: str, requested_venue: str | None
) -> tuple[str, str]:
    raw_sym = symbol.strip()
    if requested_venue == VENUE_YAHOO:
        return VENUE_YAHOO, raw_sym.upper()
    if requested_venue == VENUE_ALPACA_STOCKS:
        return VENUE_ALPACA_STOCKS, raw_sym.upper()
    if requested_venue == VENUE_DUKASCOPY:
        return VENUE_DUKASCOPY, raw_sym.upper().removesuffix("=X")
    with _session_factory(request)() as session:
        if requested_venue is None:
            inst = resolve_instrument(session, raw_sym, venue=VENUE_BINANCE_SPOT)
            if inst is not None and inst.venue == VENUE_BINANCE_SPOT:
                return VENUE_BINANCE_SPOT, inst.venue_symbol
            inst_any = resolve_instrument(session, raw_sym)
            if inst_any is not None and inst_any.venue == VENUE_YAHOO:
                return VENUE_YAHOO, inst_any.venue_symbol
            if any(ch in raw_sym for ch in (".", "=", "^")) or len(raw_sym) <= 5:
                return VENUE_YAHOO, raw_sym.upper()
            raise HTTPException(status_code=404, detail=f"Unknown symbol '{symbol}'")
        inst = resolve_instrument(session, raw_sym, venue=requested_venue)
    if requested_venue == VENUE_BINANCE_SPOT:
        if inst is None or inst.venue != VENUE_BINANCE_SPOT:
            raise HTTPException(status_code=404, detail=f"Unknown Binance spot symbol '{symbol}'")
        return VENUE_BINANCE_SPOT, inst.venue_symbol
    raise HTTPException(status_code=400, detail=f"Unsupported download venue '{requested_venue}'")


@router.get("/data/coverage")
def get_data_coverage(symbol: str, request: Request, venue: str | None = None) -> dict[str, Any]:
    return build_data_coverage(_session_factory(request), _data_dir(request), symbol, venue=venue)


@router.get("/data/inventory")
def get_data_inventory(request: Request, search: str = "", asset_class: str = "") -> dict[str, Any]:
    return build_data_inventory(
        _session_factory(request),
        _data_dir(request),
        _registry(request),
        search=search,
        asset_class=asset_class,
    )


@router.get("/data/preview")
def preview_local_dataset(
    venue: str,
    venue_symbol: str,
    request: Request,
    interval: str = "1d",
    limit: int = 500,
    before_ts: int | None = None,
    after_ts: int | None = None,
) -> dict[str, Any]:
    return preview_local_dataset_payload(
        _data_dir(request),
        venue,
        venue_symbol,
        interval=interval,
        limit=limit,
        before_ts=before_ts,
        after_ts=after_ts,
    )


@router.post("/data/download", status_code=status.HTTP_202_ACCEPTED)
def start_data_download(body: DownloadDataRequest, request: Request) -> dict[str, Any]:
    """Start a bounded background download job for Binance Spot or Yahoo Finance (1d/1h)."""
    venue, venue_sym = _resolve_target_venue(request, body.symbol, body.venue)
    try:
        tf = validate_timeframe(body.interval)
        validate_month(body.start_month)
        validate_month(body.end_month)
        months = iter_months(body.start_month, body.end_month)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc

    if venue == VENUE_YAHOO:
        if tf not in YAHOO_DOWNLOAD_INTERVALS:
            supported = ", ".join(YAHOO_DOWNLOAD_INTERVALS)
            raise HTTPException(
                status_code=400,
                detail=f"Yahoo downloads support {supported} (got '{tf}')",
            )
        cap = MAX_YAHOO_1D_MONTHS if tf == "1d" else MAX_YAHOO_INTRADAY_MONTHS
        if len(months) > cap:
            raise HTTPException(
                status_code=400,
                detail=f"At most {cap} months per Yahoo {tf} download (requested {len(months)})",
            )
    elif venue == VENUE_ALPACA_STOCKS:
        try:
            venue_sym = validate_venue_symbol(venue_sym, venue=VENUE_ALPACA_STOCKS)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if len(months) > MAX_ALPACA_MONTHS:
            raise HTTPException(
                status_code=400,
                detail=f"At most {MAX_ALPACA_MONTHS} months per Alpaca download",
            )
    elif venue == VENUE_DUKASCOPY:
        try:
            venue_sym = validate_venue_symbol(venue_sym, venue=VENUE_DUKASCOPY)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        if tf not in DUKASCOPY_INTERVALS:
            supported = ", ".join(DUKASCOPY_INTERVALS)
            raise HTTPException(
                status_code=400,
                detail=f"Dukascopy downloads support {supported} (got '{tf}')",
            )
        if len(months) > MAX_DUKASCOPY_MONTHS:
            raise HTTPException(
                status_code=400,
                detail=f"At most {MAX_DUKASCOPY_MONTHS} months per Dukascopy download",
            )
    else:
        if len(months) > MAX_BINANCE_MONTHS:
            raise HTTPException(
                status_code=400,
                detail=(
                    f"At most {MAX_BINANCE_MONTHS} months per download (requested {len(months)})"
                ),
            )
        current_month = datetime.now(tz=UTC).strftime("%Y-%m")
        if any(m >= current_month for m in months):
            raise HTTPException(
                status_code=400,
                detail=(
                    f"Month {current_month} is not complete yet — "
                    f"choose months before {current_month}"
                ),
            )

    job = _registry(request).start(
        data_dir=_data_dir(request),
        session_factory=_session_factory(request),
        venue=venue,
        venue_symbol=venue_sym,
        interval=tf,
        months=months,
        force=body.force,
    )
    return {"job_id": job.job_id, "status": job.status, "total": job.total, "venue": venue}


@router.get("/data/download/{job_id}")
def get_data_download(job_id: str, request: Request) -> dict[str, Any]:
    snapshot = _registry(request).snapshot(job_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail=f"Download job '{job_id}' not found")
    return snapshot


@router.post("/data/download/{job_id}/cancel")
def cancel_data_download(job_id: str, request: Request) -> dict[str, Any]:
    snapshot = _registry(request).cancel(job_id)
    if snapshot is None:
        raise HTTPException(status_code=404, detail=f"Download job '{job_id}' not found")
    return snapshot


@router.delete("/data/{venue}/{venue_symbol}")
def delete_dataset(
    venue: str,
    venue_symbol: str,
    request: Request,
    interval: str | None = None,
) -> dict[str, Any]:
    return delete_dataset_payload(
        _session_factory(request), _data_dir(request), venue, venue_symbol, interval=interval
    )


@router.delete("/data/instruments/{venue}/{venue_symbol}")
def remove_custom_instrument(
    venue: str,
    venue_symbol: str,
    request: Request,
) -> dict[str, Any]:
    return remove_custom_instrument_payload(
        _session_factory(request), _data_dir(request), venue, venue_symbol
    )
