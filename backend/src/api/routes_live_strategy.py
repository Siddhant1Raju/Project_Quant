"""FastAPI routes for Nautilus live strategy lifecycle, account mirror, and WS relay."""

from __future__ import annotations

import uuid
from decimal import Decimal
from typing import Any

from fastapi import APIRouter, HTTPException, Request, status
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from brokers.risk_guard import RiskViolationError, assert_live_script_allowed
from nt_engine.live_supervisor import LiveNodeSupervisor
from nt_engine.persistence import (
    DEFAULT_LIVE_ACCOUNT_ID,
    account_to_dict,
    fill_to_dict,
    order_to_dict,
    position_to_dict,
)
from nt_engine.strategies import BUILTIN_STRATEGY_REGISTRY
from nt_engine.ws_bridge import RELAY_TOKEN_HEADER, is_trusted_relay_request
from quant_engine.db.models import (
    AccountRow,
    FillRow,
    Instrument,
    LiveStrategyRunRow,
    OrderRow,
    PositionRow,
)

ALLOWED_RELAY_CHANNELS: frozenset[str] = frozenset({"orders", "positions", "account"})

router = APIRouter(prefix="/api/live", tags=["live-strategy"])


class StartLiveStrategyRequest(BaseModel):
    account_id: str | None = None
    script_id: str = Field(..., min_length=1, max_length=64)
    strategy_class: str | None = None
    venue: str = Field(default="binance_futures", min_length=1, max_length=32)
    venue_symbol: str = Field(..., min_length=1, max_length=32)
    initial_cash: Decimal | None = Field(default=None, gt=Decimal("0"))
    params: dict[str, Any] = Field(default_factory=dict)


def _session_factory(request: Request) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    return factory


def _supervisor(request: Request) -> LiveNodeSupervisor:
    sup: LiveNodeSupervisor = request.app.state.live_supervisor
    return sup


def _run_to_dict(row: LiveStrategyRunRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "script_id": row.script_id,
        "strategy_class": row.strategy_class,
        "venue": row.venue,
        "venue_symbol": row.venue_symbol,
        "params": row.params_json,
        "status": row.status,
        "node_instance_id": row.node_instance_id,
        "error_message": row.error_message,
        "started_at": row.started_at.isoformat() if row.started_at else None,
        "stopped_at": row.stopped_at.isoformat() if row.stopped_at else None,
        "created_at": row.created_at.isoformat(),
    }


@router.get("/strategy")
def list_live_strategies(request: Request) -> list[dict[str, Any]]:
    sup = _supervisor(request)
    factory = _session_factory(request)
    with factory() as session:
        rows = (
            session.execute(
                select(LiveStrategyRunRow).order_by(LiveStrategyRunRow.created_at.desc()).limit(50)
            )
            .scalars()
            .all()
        )
        ids = [r.id for r in rows]
    for rid in ids:
        sup.poll_health(rid)
    with factory() as session:
        refreshed = (
            session.execute(
                select(LiveStrategyRunRow).order_by(LiveStrategyRunRow.created_at.desc()).limit(50)
            )
            .scalars()
            .all()
        )
        return [_run_to_dict(r) for r in refreshed]


@router.get("/strategy/{run_id}")
def get_live_strategy(run_id: str, request: Request) -> dict[str, Any]:
    _supervisor(request).poll_health(run_id)
    with _session_factory(request)() as session:
        row = session.get(LiveStrategyRunRow, run_id)
        if row is None:
            raise HTTPException(status_code=404, detail=f"Live strategy '{run_id}' not found")
        return _run_to_dict(row)


@router.post("/strategy", status_code=status.HTTP_202_ACCEPTED)
def start_live_strategy(body: StartLiveStrategyRequest, request: Request) -> dict[str, Any]:
    venue = body.venue.strip().lower()
    if venue not in ("binance_spot", "binance_futures"):
        raise HTTPException(status_code=400, detail=f"Unsupported live venue '{body.venue}'")
    venue_symbol = body.venue_symbol.strip().upper()
    account_id = body.account_id or DEFAULT_LIVE_ACCOUNT_ID

    factory = _session_factory(request)
    with factory() as session:
        try:
            script = assert_live_script_allowed(session, body.script_id)
        except RiskViolationError as exc:
            raise HTTPException(status_code=403, detail=str(exc)) from exc
        if script.id not in BUILTIN_STRATEGY_REGISTRY:
            raise HTTPException(
                status_code=403,
                detail=f"Strategy '{script.id}' is not registered for live execution",
            )
        inst_id = f"{venue}:{venue_symbol}"
        if session.get(Instrument, inst_id) is None:
            raise HTTPException(status_code=404, detail=f"Unknown instrument '{inst_id}'")
        acct = session.get(AccountRow, account_id)
        if acct is None:
            seed = body.initial_cash if body.initial_cash is not None else Decimal("0")
            acct = AccountRow(
                id=account_id,
                label="Live Nautilus Account",
                venue=venue,
                quote_currency="USDT",
                initial_cash=seed,
                cash=seed,
                status="ACTIVE",
            )
            session.add(acct)
            session.flush()
        elif body.initial_cash is not None and acct.initial_cash <= Decimal("0"):
            has_fills = (
                session.execute(
                    select(FillRow.id).where(FillRow.account_id == account_id).limit(1)
                ).scalar_one_or_none()
                is not None
            )
            if not has_fills:
                acct.initial_cash = body.initial_cash
                if acct.cash <= Decimal("0"):
                    acct.cash = body.initial_cash
                session.flush()

        strat_cls, _cfg_cls = BUILTIN_STRATEGY_REGISTRY[script.id]
        run_id = str(uuid.uuid4())
        row = LiveStrategyRunRow(
            id=run_id,
            account_id=account_id,
            script_id=script.id,
            strategy_class=body.strategy_class or f"{strat_cls.__module__}.{strat_cls.__name__}",
            venue=venue,
            venue_symbol=venue_symbol,
            params_json=body.params,
            status="starting",
        )
        session.add(row)
        session.commit()
        dto = _run_to_dict(row)

    try:
        _supervisor(request).start(run_id)
    except Exception as exc:
        with factory() as session:
            failed = session.get(LiveStrategyRunRow, run_id)
            if failed is not None:
                failed.status = "failed"
                failed.error_message = str(exc)[:2000]
                session.commit()
        raise HTTPException(status_code=500, detail=f"Failed to spawn live node: {exc}") from exc
    return dto


@router.post("/strategy/{run_id}/stop")
def stop_live_strategy(run_id: str, request: Request) -> dict[str, Any]:
    ok = _supervisor(request).request_stop(run_id)
    if not ok:
        raise HTTPException(status_code=404, detail=f"Live strategy '{run_id}' not found")
    with _session_factory(request)() as session:
        row = session.get(LiveStrategyRunRow, run_id)
        current_status = row.status if row is not None else "stopping"
    return {"id": run_id, "status": current_status}


@router.get("/account")
def get_live_account(request: Request, account_id: str | None = None) -> dict[str, Any]:
    aid = account_id or DEFAULT_LIVE_ACCOUNT_ID
    with _session_factory(request)() as session:
        acct = session.get(AccountRow, aid)
        latest_run = session.execute(
            select(LiveStrategyRunRow)
            .where(LiveStrategyRunRow.account_id == aid)
            .order_by(LiveStrategyRunRow.created_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        lev = (
            Decimal(str((latest_run.params_json or {}).get("leverage", 5)))
            if latest_run and latest_run.venue == "binance_futures"
            else Decimal("1")
        )
        positions = (
            session.execute(select(PositionRow).where(PositionRow.account_id == aid))
            .scalars()
            .all()
        )
        orders = (
            session.execute(
                select(OrderRow)
                .where(OrderRow.account_id == aid)
                .order_by(OrderRow.updated_at.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        fills = (
            session.execute(
                select(FillRow)
                .where(FillRow.account_id == aid)
                .order_by(FillRow.created_at.desc())
                .limit(100)
            )
            .scalars()
            .all()
        )
        pos_dtos: list[dict[str, Any]] = []
        for p in positions:
            inst_row = session.get(Instrument, p.instrument_id)
            raw_mult = (inst_row.extra_json or {}).get("multiplier", "1") if inst_row else "1"
            pos_dtos.append(position_to_dict(p, leverage=lev, multiplier=Decimal(str(raw_mult))))
        return {
            "account": account_to_dict(acct) if acct is not None else None,
            "positions": pos_dtos,
            "orders": [order_to_dict(o) for o in orders],
            "fills": [fill_to_dict(f) for f in fills],
        }


@router.post("/ws-relay")
async def relay_live_ws_event(body: dict[str, Any], request: Request) -> dict[str, Any]:
    """Loopback-only authenticated relay publishing live_node events onto MarketWsHub."""
    client_host = request.client.host if request.client is not None else None
    token_hdr = request.headers.get(RELAY_TOKEN_HEADER)
    expected: str = request.app.state.ws_relay_token
    if not is_trusted_relay_request(client_host, token_hdr, expected):
        raise HTTPException(status_code=403, detail="Forbidden: loopback relay auth required")
    channel = str(body.get("channel", "account"))
    if channel not in ALLOWED_RELAY_CHANNELS:
        raise HTTPException(status_code=400, detail=f"Invalid relay channel '{channel}'")
    request.app.state.ws_hub.publish_channel_event(channel, body)
    return {"relayed": True, "channel": channel}
