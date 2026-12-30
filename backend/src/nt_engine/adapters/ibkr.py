"""Interactive Brokers live adapter wrapper, port/mode safety, and client_id allocator."""

from __future__ import annotations

import os
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from nautilus_trader.model.identifiers import InstrumentId
from sqlalchemy import select
from sqlalchemy.orm import Session

from quant_engine.db.models import AccountRow, LiveStrategyRunRow

IBKR_VENUE = "ibkr"
IBKR_CLIENT_NAME = "INTERACTIVE_BROKERS"
IBKR_PAPER_GATEWAY_PORT = 4002
IBKR_LIVE_GATEWAY_PORT = 4001
IBKR_PAPER_TWS_PORT = 7497
IBKR_LIVE_TWS_PORT = 7496
_PAPER_PORTS = frozenset({IBKR_PAPER_GATEWAY_PORT, IBKR_PAPER_TWS_PORT})
_LIVE_PORTS = frozenset({IBKR_LIVE_GATEWAY_PORT, IBKR_LIVE_TWS_PORT})
_ACTIVE_RUN_STATUSES = ("pending", "starting", "running", "stopping")


@dataclass(frozen=True)
class IbkrConnectionConfig:
    """Validated non-secret IB Gateway / TWS connection config (defaults to paper 4002)."""

    host: str
    port: int
    client_id: int
    account_code: str
    mode: str = "paper"  # "paper" | "live"
    use_rth: bool = True


def resolve_live_account_id(venue: str, account_code: str) -> str:
    """Build an isolated live account row ID scoped strictly per (venue, account_code)."""
    v = venue.strip().lower()
    code = account_code.strip().upper()
    if not v or not code:
        raise ValueError("Both venue and account_code are required for live account isolation")
    return f"live:{v}:{code}"


def ensure_ibkr_account_row(
    session: Session,
    *,
    account_code: str,
    quote_currency: str = "USD",
    initial_cash: Decimal = Decimal("0"),
) -> AccountRow:
    """Create or fetch the isolated AccountRow for an (ibkr, account_code) pair."""
    account_id = resolve_live_account_id(IBKR_VENUE, account_code)
    existing = session.get(AccountRow, account_id)
    if existing is not None:
        return existing
    row = AccountRow(
        id=account_id,
        label=f"IBKR {account_code.strip().upper()}",
        venue=IBKR_VENUE,
        quote_currency=quote_currency.strip().upper(),
        initial_cash=initial_cash,
        cash=initial_cash,
        status="ACTIVE",
    )
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def resolve_ibkr_connection(
    raw: Mapping[str, Any],
    *,
    env_mode: str | None = None,
    client_id: int | None = None,
) -> IbkrConnectionConfig:
    """Validate IBKR connection parameters with paper-port default and live opt-in guard."""
    effective_env = (
        env_mode if env_mode is not None else os.environ.get("IBKR_MODE", "paper")
    ).strip()
    mode = str(raw.get("mode", effective_env or "paper")).strip().lower()
    if mode not in ("paper", "live"):
        raise ValueError(f"Unsupported IBKR mode '{mode}' (expected 'paper' or 'live')")
    if mode == "live" and effective_env.lower() != "live":
        raise ValueError(
            "IBKR live trading requires explicit IBKR_MODE=live opt-in (refusing live connection)"
        )

    default_port = IBKR_LIVE_GATEWAY_PORT if mode == "live" else IBKR_PAPER_GATEWAY_PORT
    raw_port = raw.get("port", default_port)
    if isinstance(raw_port, bool):
        raise ValueError("IBKR port must be an integer, not bool")
    port = int(raw_port)
    if port <= 0 or port > 65535:
        raise ValueError(f"Invalid IBKR port {port}")
    if mode == "paper" and port in _LIVE_PORTS:
        raise ValueError(f"Refusing live IBKR port {port} while mode='paper'")
    if mode == "live" and port in _PAPER_PORTS:
        raise ValueError(f"Refusing paper IBKR port {port} while mode='live'")

    raw_cid = client_id if client_id is not None else raw.get("client_id", 10)
    if isinstance(raw_cid, bool):
        raise ValueError("IBKR client_id must be an integer, not bool")
    cid = int(raw_cid)
    if cid <= 0:
        raise ValueError(f"IBKR client_id must be >= 1 (0 reserved for TWS GUI), got {cid}")

    account_code = str(raw.get("account_code", "")).strip().upper()
    if not account_code:
        raise ValueError("IBKR account_code is required (never hardcoded)")
    host = str(raw.get("host", "127.0.0.1")).strip() or "127.0.0.1"
    use_rth = bool(raw.get("use_rth", True))
    return IbkrConnectionConfig(
        host=host,
        port=port,
        client_id=cid,
        account_code=account_code,
        mode=mode,
        use_rth=use_rth,
    )


def allocate_ibkr_client_id(
    session: Session,
    *,
    start: int = 10,
    stride: int = 10,
    max_id: int = 990,
) -> int:
    """Allocate an unused contiguous client_id band slot across active IBKR live runs."""
    if start <= 0 or stride <= 0 or max_id < start:
        raise ValueError("Invalid client_id allocator bounds")
    rows = (
        session.execute(
            select(LiveStrategyRunRow.params_json).where(
                LiveStrategyRunRow.venue == IBKR_VENUE,
                LiveStrategyRunRow.status.in_(_ACTIVE_RUN_STATUSES),
            )
        )
        .scalars()
        .all()
    )
    used: set[int] = set()
    for params in rows:
        raw_cid = (params or {}).get("ibkr_client_id")
        if isinstance(raw_cid, int) and not isinstance(raw_cid, bool):
            used.add(raw_cid)
    for candidate in range(start, max_id + 1, stride):
        if candidate not in used:
            return candidate
    raise RuntimeError(f"No free IBKR client_id slots left in [{start}..{max_id}] step {stride}")


def build_ibkr_node_configs(
    conn: IbkrConnectionConfig,
    *,
    load_ids: frozenset[InstrumentId] | None = None,
    load_contracts: frozenset[Any] | None = None,
) -> tuple[Any, Any, Any, Any]:
    """Lazily import Nautilus IBKR adapter and construct (data_cfg, exec_cfg, data_fac, exec_fac).

    Raises an actionable RuntimeError when the optional ``ibkr`` extra (``nautilus-ibapi``)
    is not installed in the current environment.
    """
    try:
        from nautilus_trader.adapters.interactive_brokers.config import (
            InteractiveBrokersDataClientConfig,
            InteractiveBrokersExecClientConfig,
            InteractiveBrokersInstrumentProviderConfig,
        )
        from nautilus_trader.adapters.interactive_brokers.factories import (
            InteractiveBrokersLiveDataClientFactory,
            InteractiveBrokersLiveExecClientFactory,
        )
    except ModuleNotFoundError as exc:
        raise RuntimeError(
            "IBKR adapter requires optional extra 'ibkr' (nautilus-ibapi). "
            "Install with: uv sync --project backend --extra ibkr"
        ) from exc

    provider_kwargs: dict[str, Any] = {"load_all": False}
    if load_ids is not None:
        provider_kwargs["load_ids"] = load_ids
    if load_contracts is not None:
        provider_kwargs["load_contracts"] = load_contracts
    provider_cfg = InteractiveBrokersInstrumentProviderConfig(**provider_kwargs)

    data_cfg = InteractiveBrokersDataClientConfig(
        instrument_provider=provider_cfg,
        ibg_host=conn.host,
        ibg_port=conn.port,
        ibg_client_id=conn.client_id,
        use_regular_trading_hours=conn.use_rth,
    )
    exec_cfg = InteractiveBrokersExecClientConfig(
        instrument_provider=provider_cfg,
        ibg_host=conn.host,
        ibg_port=conn.port,
        ibg_client_id=conn.client_id,
        account_id=conn.account_code,
    )
    return (
        data_cfg,
        exec_cfg,
        InteractiveBrokersLiveDataClientFactory,
        InteractiveBrokersLiveExecClientFactory,
    )
