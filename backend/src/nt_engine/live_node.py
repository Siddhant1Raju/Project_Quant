"""Separate NautilusTrader TradingNode process for Binance USD-M (DEMO/testnet/live)."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

from nautilus_trader.adapters.binance import (
    BinanceAccountType,
    BinanceDataClientConfig,
    BinanceExecClientConfig,
    BinanceInstrumentProviderConfig,
)
from nautilus_trader.adapters.binance.common.enums import BinanceEnvironment
from nautilus_trader.adapters.binance.factories import (
    BinanceLiveDataClientFactory,
    BinanceLiveExecClientFactory,
)
from nautilus_trader.config import (
    CacheConfig,
    LiveDataEngineConfig,
    LiveExecEngineConfig,
    LiveRiskEngineConfig,
    LoggingConfig,
)
from nautilus_trader.live.config import TradingNodeConfig
from nautilus_trader.live.node import TradingNode
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Quantity
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker

from brokers.credentials import decrypt_credentials
from brokers.risk_guard import RiskViolationError, assert_live_script_allowed
from nt_engine.bars import make_bar_type
from nt_engine.instruments import make_instrument_id, strip_decimal_zeros
from nt_engine.live_guard import attach_live_guards, is_kill_switch_active
from nt_engine.strategies import BUILTIN_STRATEGY_REGISTRY
from nt_engine.timeframes import interval_to_nt_spec
from nt_engine.ws_bridge import RelayClient
from quant_engine.db.models import (
    BrokerCredentialRow,
    Instrument,
    LiveStrategyRunRow,
    RiskGuardConfigRow,
)
from quant_engine.db.session import create_db_engine, create_session_factory, session_scope


def _resolve_binance_env(params: dict[str, Any]) -> BinanceEnvironment:
    raw = str(params.get("environment", "DEMO")).upper()
    if raw == "LIVE":
        return BinanceEnvironment.LIVE
    if raw == "TESTNET":
        return BinanceEnvironment.TESTNET
    return BinanceEnvironment.DEMO


def build_live_trading_node(
    session_factory: sessionmaker[Session],
    *,
    run_id: str,
    stop_file: Path,
    relay: RelayClient | None = None,
) -> TradingNode:
    """Build (but do not start) a configured Nautilus TradingNode for run_id."""
    with session_scope(session_factory) as session:
        run = session.get(LiveStrategyRunRow, run_id)
        if run is None:
            raise ValueError(f"Unknown live_strategy_runs id '{run_id}'")
        script = assert_live_script_allowed(session, run.script_id)
        if script.id not in BUILTIN_STRATEGY_REGISTRY:
            raise RiskViolationError(f"Strategy '{script.id}' is not registered for live execution")
        inst_db_id = f"{run.venue}:{run.venue_symbol}"
        inst = session.get(Instrument, inst_db_id)
        if inst is None:
            raise ValueError(f"Unknown instrument '{inst_db_id}'")
        cred = session.execute(
            select(BrokerCredentialRow)
            .where(BrokerCredentialRow.venue == run.venue)
            .order_by(BrokerCredentialRow.updated_at.desc())
            .limit(1)
        ).scalar_one_or_none()
        if cred is None:
            raise ValueError(f"No encrypted credentials stored for venue '{run.venue}'")
        api_key, api_secret = decrypt_credentials(cred.encrypted_payload)
        risk_cfg = session.get(RiskGuardConfigRow, run.account_id)
        max_order_int = max(1, int(risk_cfg.max_order_notional)) if risk_cfg is not None else 10_000
        params = dict(run.params_json or {})
        account_id, script_id = run.account_id, run.script_id
        venue_str, venue_sym, display_sym = run.venue, run.venue_symbol, inst.display_symbol
        quote_asset, step_size, min_notional = inst.quote_asset, inst.step_size, inst.min_notional
        taker_bps = inst.taker_fee_bps
        raw_mult = (inst.extra_json or {}).get("multiplier", "1")
        multiplier = Decimal(str(raw_mult))
        if not multiplier.is_finite() or multiplier <= Decimal("0"):
            raise RiskViolationError(f"Invalid instrument multiplier ({multiplier})")

    env = _resolve_binance_env(params)
    nt_inst_id = make_instrument_id(venue_str, venue_sym)
    step, agg = interval_to_nt_spec(str(params.get("interval", "1h")))
    bar_type = make_bar_type(nt_inst_id, step, agg)
    acct_type = (
        BinanceAccountType.USDT_FUTURES
        if venue_str == "binance_futures"
        else BinanceAccountType.SPOT
    )

    inst_provider_cfg = BinanceInstrumentProviderConfig(
        load_all=False,
        load_ids=frozenset({nt_inst_id}),
    )
    config = TradingNodeConfig(
        trader_id=TraderId(f"LIVE-{run_id[:8]}"),
        logging=LoggingConfig(log_level="ERROR"),
        cache=CacheConfig(database=None),
        data_engine=LiveDataEngineConfig(),
        risk_engine=LiveRiskEngineConfig(max_notional_per_order={str(nt_inst_id): max_order_int}),
        exec_engine=LiveExecEngineConfig(reconciliation=True, reconciliation_lookback_mins=60),
        data_clients={
            "BINANCE": BinanceDataClientConfig(
                api_key=api_key,
                api_secret=api_secret,
                account_type=acct_type,
                environment=env,
                instrument_provider=inst_provider_cfg,
            )
        },
        exec_clients={
            "BINANCE": BinanceExecClientConfig(
                api_key=api_key,
                api_secret=api_secret,
                account_type=acct_type,
                environment=env,
                instrument_provider=inst_provider_cfg,
            )
        },
    )
    node = TradingNode(config=config)
    node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)
    node.add_exec_client_factory("BINANCE", BinanceLiveExecClientFactory)
    node.build()

    strat_cls, cfg_cls = BUILTIN_STRATEGY_REGISTRY[script_id]
    size_qty = Quantity.from_str(strip_decimal_zeros(step_size))
    strategy = strat_cls(
        cfg_cls(),
        venue=Venue("BINANCE"),
        instrument_id=nt_inst_id,
        bar_type=bar_type,
        quote_currency=quote_asset,
        size_precision=size_qty.precision,
        size_increment=size_qty.as_decimal(),
        min_notional=Decimal(min_notional),
        taker_fee_rate=Decimal(taker_bps) / Decimal("10000"),
        leverage=Decimal(str(params.get("leverage", 5)))
        if venue_str == "binance_futures"
        else Decimal("1"),
        multiplier=multiplier,
        params=params,
    )
    attach_live_guards(
        strategy,
        session_factory=session_factory,
        relay=relay or RelayClient(),
        account_id=account_id,
        script_id=script_id,
        instrument_db_id=inst_db_id,
        venue_symbol=venue_sym,
        display_symbol=display_sym,
        stop_file=stop_file,
        multiplier=multiplier,
    )
    node.trader.add_strategy(strategy)
    return node


async def _run_live_async(run_id: str, stop_file: Path) -> None:
    engine = create_db_engine()
    factory = create_session_factory(engine)
    node: TradingNode | None = None
    try:
        with session_scope(factory) as session:
            run = session.get(LiveStrategyRunRow, run_id)
            account_id = run.account_id if run is not None else ""
        node = build_live_trading_node(factory, run_id=run_id, stop_file=stop_file)
        with session_scope(factory) as session:
            row = session.get(LiveStrategyRunRow, run_id)
            if row is not None and row.status == "starting":
                row.status = "running"
        run_task = asyncio.create_task(node.run_async())
        stopped_by_request = False
        while not run_task.done():
            if stop_file.exists() or (account_id and is_kill_switch_active(factory, account_id)):
                stopped_by_request = True
                for strat in node.trader.strategies():
                    with contextlib.suppress(Exception):
                        strat.cancel_all_orders(strat._instrument_id)
                with contextlib.suppress(Exception):
                    await node.stop_async()
                with contextlib.suppress(TimeoutError, Exception):
                    await asyncio.wait_for(run_task, timeout=10.0)
                break
            await asyncio.sleep(1.0)
        if not stopped_by_request and run_task.done():
            # Propagate any startup/runtime exception so status transitions to 'failed'.
            exc = run_task.exception()
            if exc is not None:
                raise exc
        with session_scope(factory) as session:
            row = session.get(LiveStrategyRunRow, run_id)
            if row is not None:
                row.status = "stopped"
                row.stopped_at = datetime.now(tz=UTC)
    except Exception as exc:
        with session_scope(factory) as session:
            row = session.get(LiveStrategyRunRow, run_id)
            if row is not None:
                row.status = "failed"
                row.error_message = str(exc)[:2000]
                row.stopped_at = datetime.now(tz=UTC)
        raise
    finally:
        if node is not None:
            with contextlib.suppress(Exception):
                node.dispose()
        with contextlib.suppress(Exception):
            engine.dispose()


def main() -> int:
    parser = argparse.ArgumentParser(description="NautilusTrader live strategy node")
    parser.add_argument("--run-id", required=True)
    parser.add_argument("--stop-file", required=True)
    args = parser.parse_args()
    try:
        asyncio.run(_run_live_async(args.run_id, Path(args.stop_file)))
    except RuntimeError as exc:
        if "Event loop stopped before Future completed" not in str(exc):
            raise
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
