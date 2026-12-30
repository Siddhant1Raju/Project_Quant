"""FastAPI routes: Risk Guard, encrypted credentials, live order history, and Kill-All."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, HTTPException, Query, Request
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from api.routes_live_schemas import (
    DEFAULT_PAPER_ACCOUNT_ID,
    KillAllRequest,
    RiskConfigUpdateRequest,
    StoreCredentialRequest,
)
from brokers.credentials import decrypt_credentials, mask_api_key, store_broker_credential
from brokers.risk_guard import get_or_create_risk_config, read_risk_config_dict
from quant_engine.db.models import AccountRow, BrokerCredentialRow, LiveOrderReconciliationRow

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api", tags=["live"])


def _sf(request: Request) -> sessionmaker[Session]:
    factory: sessionmaker[Session] = request.app.state.session_factory
    return factory


def _to_reconciliation_dict(row: LiveOrderReconciliationRow) -> dict[str, Any]:
    return {
        "id": row.id,
        "account_id": row.account_id,
        "venue": row.venue,
        "venue_symbol": row.venue_symbol,
        "client_order_id": row.client_order_id,
        "exchange_order_id": row.exchange_order_id,
        "side": row.side,
        "order_type": row.order_type,
        "requested_qty": float(row.requested_qty),
        "executed_qty": float(row.executed_qty),
        "avg_fill_price": float(row.avg_fill_price) if row.avg_fill_price is not None else None,
        "state": row.state,
        "last_error": row.last_error,
        "updated_at": row.updated_at.isoformat(),
    }


@router.get("/live/risk-config")
def get_risk_config(
    request: Request, account_id: str = Query(default=DEFAULT_PAPER_ACCOUNT_ID)
) -> dict[str, Any]:
    with _sf(request)() as session:
        return read_risk_config_dict(session, account_id)


@router.put("/live/risk-config")
def update_risk_config(body: RiskConfigUpdateRequest, request: Request) -> dict[str, Any]:
    with _sf(request)() as session:
        if session.get(AccountRow, body.account_id) is None:
            raise HTTPException(status_code=404, detail=f"Unknown account_id '{body.account_id}'")
        cfg = get_or_create_risk_config(session, body.account_id)
        cfg.max_order_notional = body.max_order_notional
        cfg.max_position_notional = body.max_position_notional
        cfg.daily_drawdown_limit_pct = body.daily_drawdown_limit_pct
        cfg.symbol_whitelist_json = [s.strip().upper() for s in body.symbol_whitelist if s.strip()]
        cfg.kill_switch_active = body.kill_switch_active
        cfg.allow_custom_scripts_live = False  # Enforced built-in/vetted only in live mode
        session.commit()
        session.refresh(cfg)
        return {
            "account_id": cfg.account_id,
            "max_order_notional": float(cfg.max_order_notional),
            "max_position_notional": float(cfg.max_position_notional),
            "daily_drawdown_limit_pct": float(cfg.daily_drawdown_limit_pct),
            "symbol_whitelist": cfg.symbol_whitelist_json or [],
            "kill_switch_active": cfg.kill_switch_active,
            "allow_custom_scripts_live": cfg.allow_custom_scripts_live,
        }


@router.get("/live/credentials")
def list_credentials(request: Request) -> list[dict[str, Any]]:
    with _sf(request)() as session:
        rows = (
            session.execute(
                select(BrokerCredentialRow).order_by(BrokerCredentialRow.created_at.desc())
            )
            .scalars()
            .all()
        )
        out: list[dict[str, Any]] = []
        for r in rows:
            try:
                api_key, _ = decrypt_credentials(r.encrypted_payload)
                preview = mask_api_key(api_key)
            except Exception:
                preview = "****"
            out.append(
                {
                    "id": r.id,
                    "venue": r.venue,
                    "label": r.label,
                    "key_id": r.key_id,
                    "masked_key": preview,
                    "created_at": r.created_at.isoformat(),
                }
            )
        return out


@router.post("/live/credentials")
def create_credential(body: StoreCredentialRequest, request: Request) -> dict[str, Any]:
    with _sf(request)() as session:
        row = store_broker_credential(
            session,
            venue=body.venue,
            label=body.label,
            api_key=body.api_key,
            api_secret=body.api_secret,
        )
        return {
            "id": row.id,
            "venue": row.venue,
            "label": row.label,
            "key_id": row.key_id,
            "masked_key": mask_api_key(body.api_key),
        }


@router.delete("/live/credentials/{credential_id}")
def delete_credential(credential_id: str, request: Request) -> dict[str, bool]:
    with _sf(request)() as session:
        row = session.get(BrokerCredentialRow, credential_id)
        if row is not None:
            session.delete(row)
            session.commit()
        return {"deleted": True}


@router.get("/live/orders")
def list_live_orders(
    request: Request, account_id: str = Query(default=DEFAULT_PAPER_ACCOUNT_ID)
) -> list[dict[str, Any]]:
    with _sf(request)() as session:
        rows = (
            session.execute(
                select(LiveOrderReconciliationRow)
                .where(LiveOrderReconciliationRow.account_id == account_id)
                .order_by(LiveOrderReconciliationRow.created_at.desc())
                .limit(50)
            )
            .scalars()
            .all()
        )
        return [_to_reconciliation_dict(r) for r in rows]


@router.post("/live/kill-all")
def emergency_kill_all(body: KillAllRequest, request: Request) -> dict[str, Any]:
    with _sf(request)() as session:
        if session.get(AccountRow, body.account_id) is None:
            raise HTTPException(status_code=404, detail=f"Unknown account_id '{body.account_id}'")
        cfg = get_or_create_risk_config(session, body.account_id)
        cfg.kill_switch_active = True
        pending = (
            session.execute(
                select(LiveOrderReconciliationRow).where(
                    LiveOrderReconciliationRow.account_id == body.account_id,
                    LiveOrderReconciliationRow.state.in_(("placed", "unknown")),
                )
            )
            .scalars()
            .all()
        )
        for row in pending:
            row.state = "canceled"
        session.commit()
        canceled = len(pending)

    stopped_count = 0
    if hasattr(request.app.state, "live_supervisor"):
        try:
            stopped_count = int(
                request.app.state.live_supervisor.request_stop_for_account(body.account_id)
            )
        except Exception:
            logger.exception("Kill-all committed DB flag but failed signaling live_supervisor")
            stopped_count = 0
    return {
        "kill_switch_active": True,
        "node_notified": stopped_count > 0,
        "local_records_canceled": canceled,
    }
