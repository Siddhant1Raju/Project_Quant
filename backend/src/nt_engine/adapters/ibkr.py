"""Interactive Brokers live adapter wrapper, port/mode safety, and client_id allocator."""

from __future__ import annotations

import os
import re
from collections.abc import Mapping
from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from nautilus_trader.model.identifiers import InstrumentId
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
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
_IB_FALLBACK_BAND = 5  # Nautilus InteractiveBrokersClient._max_client_id_offset = 4
_IBKR_ALLOC_LOCK_KEY = 749401
_VENUE_RE = re.compile(r"[a-z0-9_]+")
_ACCT_RE = re.compile(r"[A-Za-z0-9]+")


@dataclass(frozen=True)
class IbkrConnectionConfig:
    """Validated non-secret IB Gateway / TWS connection config (defaults to paper 4002)."""

    host: str
    port: int
    client_id: int
    account_code: str
    mode: str = "paper"  # "paper" | "live"
    use_rth: bool = True


def _parse_strict_int(raw: Any, name: str) -> int:
    if isinstance(raw, bool):
        raise ValueError(f"IBKR {name} must be an integer, not bool")
    if isinstance(raw, int):
        return raw
    if isinstance(raw, str) and raw.strip().isdigit():
        return int(raw.strip())
    raise ValueError(f"IBKR {name} must be an integer, got {raw!r}")


def _parse_strict_bool(raw: Any, name: str) -> bool:
    if isinstance(raw, bool):
        return raw
    if isinstance(raw, str):
        low = raw.strip().lower()
        if low in ("true", "1"):
            return True
        if low in ("false", "0"):
            return False
    raise ValueError(f"IBKR {name} must be a bool, got {raw!r}")


def resolve_live_account_id(venue: str, account_code: str) -> str:
    """Build an isolated live account row ID (<=64 chars) strictly per (venue, account_code)."""
    v = venue.strip().lower()
    code = account_code.strip().upper()
    if not _VENUE_RE.fullmatch(v):
        raise ValueError(f"Invalid venue '{venue}' for live account id")
    if not _ACCT_RE.fullmatch(code):
        raise ValueError(f"Invalid account_code '{account_code}' for live account id")
    account_id = f"live:{v}:{code}"
    if len(account_id) > 64:
        raise ValueError(f"Live account id exceeds 64 chars: '{account_id}'")
    return account_id


def ensure_ibkr_account_row(
    session: Session,
    *,
    account_code: str,
    quote_currency: str = "USD",
    initial_cash: Decimal = Decimal("0"),
) -> AccountRow:
    """Get or flush-create the isolated AccountRow for (ibkr, account_code) safely.

    Uses a savepoint and IntegrityError re-fetch without committing caller transactions.
    Callers must provision an explicit futures/equity-sized RiskGuardConfigRow (default
    get_or_create_risk_config limits of 10k/25k are sized for crypto, not CME futures).
    """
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
    try:
        with session.begin_nested():
            session.add(row)
            session.flush()
    except IntegrityError:
        fetched = session.get(AccountRow, account_id)
        if fetched is None:
            raise
        return fetched
    return row


def resolve_ibkr_connection(
    raw: Mapping[str, Any],
    *,
    env_mode: str | None = None,
    client_id: int | None = None,
    allow_custom_port: bool = False,
) -> IbkrConnectionConfig:
    """Validate IBKR connection parameters with paper-port default and dual live opt-in guard."""
    effective_env = (
        env_mode if env_mode is not None else os.environ.get("IBKR_MODE", "paper")
    ).strip()
    raw_mode = raw.get("mode", "paper")
    if not isinstance(raw_mode, str):
        raise ValueError(f"IBKR mode must be a string, got {raw_mode!r}")
    mode = raw_mode.strip().lower()
    if mode not in ("paper", "live"):
        raise ValueError(f"Unsupported IBKR mode '{mode}' (expected 'paper' or 'live')")
    if mode == "live" and effective_env.lower() != "live":
        raise ValueError(
            "IBKR live trading requires explicit IBKR_MODE=live opt-in (refusing live connection)"
        )

    default_port = IBKR_LIVE_GATEWAY_PORT if mode == "live" else IBKR_PAPER_GATEWAY_PORT
    port = _parse_strict_int(raw["port"], "port") if "port" in raw else default_port
    if port <= 0 or port > 65535:
        raise ValueError(f"Invalid IBKR port {port}")
    if mode == "paper" and port in _LIVE_PORTS:
        raise ValueError(f"Refusing live IBKR port {port} while mode='paper'")
    if not allow_custom_port:
        allowed_ports = _LIVE_PORTS if mode == "live" else _PAPER_PORTS
        if port not in allowed_ports:
            raise ValueError(
                f"Refusing IBKR port {port} for mode='{mode}' (expected one of "
                f"{sorted(allowed_ports)}; set allow_custom_port=True to override)"
            )

    cid = (
        _parse_strict_int(client_id, "client_id")
        if client_id is not None
        else (_parse_strict_int(raw["client_id"], "client_id") if "client_id" in raw else 10)
    )
    if cid <= 0 or cid > 999:
        raise ValueError(f"IBKR client_id must be in 1..999 (0 reserved for TWS GUI), got {cid}")

    raw_acct = raw.get("account_code")
    if not isinstance(raw_acct, str):
        raise ValueError("IBKR account_code must be a non-empty alphanumeric string")
    account_code = raw_acct.strip().upper()
    if not _ACCT_RE.fullmatch(account_code):
        raise ValueError(f"IBKR account_code must be alphanumeric, got {raw_acct!r}")

    if "host" in raw:
        raw_host = raw["host"]
        if not isinstance(raw_host, str) or not raw_host.strip():
            raise ValueError(f"IBKR host must be a non-empty string, got {raw_host!r}")
        host = raw_host.strip()
    else:
        host = "127.0.0.1"

    use_rth = _parse_strict_bool(raw["use_rth"], "use_rth") if "use_rth" in raw else True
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
    """Allocate a non-overlapping client_id band across active IBKR runs (advisory-locked on PG)."""
    if start <= 0 or stride <= 0 or max_id < start:
        raise ValueError("Invalid client_id allocator bounds")
    bind = session.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        session.execute(text(f"SELECT pg_advisory_xact_lock({_IBKR_ALLOC_LOCK_KEY})"))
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
        if raw_cid is None:
            continue
        try:
            used.add(_parse_strict_int(raw_cid, "ibkr_client_id"))
        except ValueError:
            continue
    for candidate in range(start, max_id + 1, stride):
        if not any(
            candidate <= u < candidate + stride or u <= candidate < u + _IB_FALLBACK_BAND
            for u in used
        ):
            return candidate
    raise RuntimeError(f"No free IBKR client_id slots left in [{start}..{max_id}] step {stride}")


def build_ibkr_node_configs(
    conn: IbkrConnectionConfig,
    *,
    load_ids: frozenset[InstrumentId] | None = None,
    load_contracts: frozenset[Any] | None = None,
) -> tuple[Any, Any, Any, Any]:
    """Lazily import Nautilus IBKR adapter and construct (data_cfg, exec_cfg, data_fac, exec_fac).

    Requires non-empty ``load_ids`` or ``load_contracts``. Raises an actionable RuntimeError when
    the optional ``ibkr`` extra (``nautilus-ibapi``) is not installed.
    """
    if not load_ids and not load_contracts:
        raise ValueError("IBKR config requires non-empty load_ids or load_contracts")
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

    provider_kwargs: dict[str, Any] = {}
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
