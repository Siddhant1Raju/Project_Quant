"""NautilusTrader low-level BacktestEngine runner for Project Quant."""

from __future__ import annotations

import contextlib
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any

import polars as pl
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import (
    LeveragedMarginModel,
    MakerTakerFeeModel,
    OneTickSlippageFillModel,
    StandardMarginModel,
)
from nautilus_trader.config import (
    DataEngineConfig,
    ExecEngineConfig,
    LoggingConfig,
    RiskEngineConfig,
)
from nautilus_trader.model.enums import AccountType, BookType, OmsType
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Currency, Money

from nt_engine.bars import df_to_nautilus_bars_for_interval
from nt_engine.dividends import build_dividend_module, load_symbol_dividends
from nt_engine.funding import FundingModule, FundingModuleConfig, load_funding_schedule
from nt_engine.instruments import build_instrument_from_payload, strip_decimal_zeros
from nt_engine.result import BacktestResult, FillHolder
from nt_engine.strategies import BUILTIN_STRATEGY_REGISTRY
from nt_engine.strategies.base import QuantBaseStrategy
from nt_engine.strategies.signal_replay import SignalReplayConfig, SignalReplayStrategy
from nt_engine.venues import (
    assert_phase1_venue_supported,
    is_dated_futures_venue,
    is_equity_venue,
    is_futures_venue,
    quote_currency_for_payload,
    venue_to_nt,
)
from quant_engine.backtest.universe import assert_symbol_in_universe_at_start
from quant_engine.data import load_candles
from quant_engine.data.corporate_actions import DividendAction
from quant_engine.data.futures_brackets import futures_symbol_dir
from quant_engine.metrics import compute_metrics
from quant_sdk.canary import verify_vectorized_prefix_canary
from quant_sdk.safety import validate_strategy_ast


def _build_strategy(
    payload: dict[str, Any],
    df: pl.DataFrame,
    *,
    venue: Venue,
    instrument: Any,
    bar_type: Any,
    quote_currency: str,
    leverage: Decimal,
    is_futures: bool,
    params: dict[str, Any],
) -> QuantBaseStrategy:
    script_id = str(payload["script_id"])
    venue_str = str(payload["venue"])
    if not is_futures and bool(params.get("allow_short", False)):
        raise ValueError("allow_short=True is only supported on futures/MARGIN venues")
    is_dated = is_dated_futures_venue(venue_str)
    whole_lot = is_equity_venue(venue_str) or is_dated
    raw_step = Decimal(strip_decimal_zeros(str(payload["step_size"])))
    size_inc = Decimal(max(1, int(raw_step))) if whole_lot else raw_step
    min_raw = payload.get("min_notional", "0") if is_dated else payload["min_notional"]
    min_notional = Decimal(str(min_raw))
    fee_bps = Decimal(str(payload.get("taker_fee_bps", "0" if whole_lot else "10")))
    taker_fee_rate = fee_bps / Decimal("10000")
    mult_raw = getattr(instrument, "multiplier", Decimal("1"))
    multiplier = (
        mult_raw.as_decimal() if hasattr(mult_raw, "as_decimal") else Decimal(str(mult_raw))
    )
    one_tick_slip = params.get("slippage_mode") == "one_tick"
    common_kwargs: dict[str, Any] = {
        "venue": venue,
        "instrument_id": instrument.id,
        "bar_type": bar_type,
        "quote_currency": quote_currency,
        "size_precision": instrument.size_precision,
        "size_increment": size_inc,
        "min_notional": min_notional,
        "taker_fee_rate": taker_fee_rate,
        "leverage": leverage,
        "multiplier": multiplier,
        "tick_size": instrument.price_increment.as_decimal() if one_tick_slip else Decimal("0"),
        "params": params,
    }

    if script_id in BUILTIN_STRATEGY_REGISTRY:
        strat_cls, cfg_cls = BUILTIN_STRATEGY_REGISTRY[script_id]
        return strat_cls(cfg_cls(), **common_kwargs)
    # Custom user script: strictly AST-validated + prefix-canary checked, backtest-only replay.
    source_code = str(payload["source_code"])
    validate_strategy_ast(source_code)
    namespace: dict[str, Any] = {}
    exec(compile(source_code, f"{script_id}.py", "exec"), namespace)  # noqa: S102
    gen_fn = namespace.get("generate_signals")
    if not callable(gen_fn):
        raise ValueError(f"Script '{script_id}' has no callable generate_signals(df, params)")
    ordered_df = df.sort("ts")
    if ordered_df.height >= 25:
        verify_vectorized_prefix_canary(ordered_df, gen_fn, params=params)
    sig_df = gen_fn(ordered_df, params)
    if not sig_df.is_empty():
        ts_col = sig_df.schema.get("ts")
        if not isinstance(ts_col, pl.Datetime) or ts_col.time_zone is None:
            raise ValueError(f"Script '{script_id}' must return timezone-aware 'ts' Datetime")
        s_ts = sig_df.get_column("ts")
        if s_ts.null_count() > 0 or s_ts.n_unique() != sig_df.height:
            raise ValueError(f"Script '{script_id}' returned null or duplicate 'ts' values")
    ts_ns = sig_df.get_column("ts").dt.epoch("ns").to_list() if not sig_df.is_empty() else []
    sig_map = {int(ts_ns[i]): dict(row) for i, row in enumerate(sig_df.iter_rows(named=True))}
    return SignalReplayStrategy(
        SignalReplayConfig(),
        signal_map=sig_map,
        price_precision=instrument.price_precision,
        **common_kwargs,
    )


def run_nautilus_backtest_df(
    df: pl.DataFrame,
    payload: dict[str, Any],
    *,
    funding_df: pl.DataFrame | None = None,
    mark_df: pl.DataFrame | None = None,
    dividends: list[DividendAction] | None = None,
) -> tuple[BacktestResult, QuantBaseStrategy]:
    """Run a Nautilus BacktestEngine backtest on an already-loaded Polars candle DataFrame."""
    if df.is_empty():
        raise ValueError("Cannot run Nautilus backtest on empty candle DataFrame")

    run_id = str(payload["run_id"])
    venue_str = str(payload["venue"])
    assert_phase1_venue_supported(venue_str)
    is_futures = is_futures_venue(venue_str)
    is_dated = is_dated_futures_venue(venue_str)
    is_margin = is_futures or is_dated
    is_equity = is_equity_venue(venue_str)
    params = dict(payload.get("params", {}))
    initial_cash = Decimal(str(payload.get("initial_cash", "10000")))
    quote_code = quote_currency_for_payload(payload)
    quote_ccy = Currency.from_str(quote_code)
    venue = Venue(venue_to_nt(venue_str))
    instrument = build_instrument_from_payload(payload)

    modules: list[Any] = []
    funding_model = "none"
    corporate_actions_model = "none"
    ordered_ts = df.sort("ts").get_column("ts").dt.epoch("ns")
    t0, t1 = int(ordered_ts[0]), int(ordered_ts[-1])
    if is_futures and funding_df is not None and not funding_df.is_empty():
        schedule = load_funding_schedule(funding_df, mark_df=mark_df, start_ts_ns=t0, end_ts_ns=t1)
        if schedule:
            mod = FundingModule(
                FundingModuleConfig(),
                instrument_id=instrument.id,
                quote_currency=quote_code,
                schedule=schedule,
            )
            modules.append(mod)
            funding_model = "simulation_module"
    elif is_equity and dividends:
        div_mod = build_dividend_module(
            dividends,
            instrument_id=instrument.id,
            quote_currency=quote_code,
            start_ts_ns=t0,
            end_ts_ns=t1,
        )
        if div_mod is not None:
            modules.append(div_mod)
            corporate_actions_model = "dividend_module"

    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("BACKTESTER-001"),
            logging=LoggingConfig(log_level="ERROR"),
            data_engine=DataEngineConfig(),
            risk_engine=RiskEngineConfig(bypass=False),
            exec_engine=ExecEngineConfig(),
            run_analysis=False,
        )
    )
    try:
        margin_mod = (
            StandardMarginModel() if is_dated else (LeveragedMarginModel() if is_futures else None)
        )
        fill_mod = OneTickSlippageFillModel() if params.get("slippage_mode") == "one_tick" else None
        engine.add_venue(
            venue=venue,
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN if is_margin else AccountType.CASH,
            starting_balances=[Money(initial_cash, quote_ccy)],
            base_currency=quote_ccy if (is_margin or is_equity) else None,
            default_leverage=Decimal(str(params.get("leverage", 5))) if is_futures else None,
            margin_model=margin_mod,
            fill_model=fill_mod,
            fee_model=MakerTakerFeeModel(),
            book_type=BookType.L1_MBP,
            bar_execution=True,
            bar_adaptive_high_low_ordering=False,
            modules=modules or None,
        )
        engine.add_instrument(instrument)
        bar_type, bars = df_to_nautilus_bars_for_interval(
            df,
            instrument.id,
            str(payload["interval"]),
            instrument.price_precision,
            instrument.size_precision,
        )
        engine.add_data(bars)
        if is_dated:
            max_lev = Decimal("1") / instrument.margin_init
            leverage = min(Decimal(str(params.get("leverage", 1))), max_lev)
        else:
            leverage = Decimal(str(params.get("leverage", 5))) if is_futures else Decimal("1")
        strategy = _build_strategy(
            payload,
            df,
            venue=venue,
            instrument=instrument,
            bar_type=bar_type,
            quote_currency=quote_code,
            leverage=leverage,
            is_futures=is_margin,
            params=params,
        )
        engine.add_strategy(strategy)
        engine.run()

        fills = strategy.captured_fills
        ac = str(payload.get("asset_class", "crypto"))
        metrics, equity_curve = compute_metrics(
            strategy.recorded_points, fills, initial_cash, asset_class=ac
        )
        return (
            BacktestResult(
                run_id=run_id,
                state=FillHolder(fills=fills),
                metrics=metrics,
                equity_curve=equity_curve,
                funding_model=funding_model,
                corporate_actions_model=corporate_actions_model,
            ),
            strategy,
        )
    finally:
        with contextlib.suppress(Exception):
            engine.dispose()


def run_nautilus_backtest(payload: dict[str, Any]) -> BacktestResult:
    """Load local Parquet candles and execute a NautilusTrader backtest for a worker payload."""
    data_dir = Path(str(payload["data_dir"]))
    venue = str(payload["venue"])
    venue_symbol = str(payload["venue_symbol"])
    interval = str(payload["interval"])
    start_ts = datetime.fromisoformat(str(payload["start_ts"])).astimezone(UTC)
    end_ts = datetime.fromisoformat(str(payload["end_ts"])).astimezone(UTC)

    df = load_candles(
        data_dir,
        venue_symbol,
        interval=interval,
        venue=venue,
        start_ts=start_ts,
        end_ts=end_ts,
    )
    if df.is_empty():
        raise ValueError(
            f"No local candles for {venue}:{venue_symbol} {interval} "
            f"in {start_ts.date()}..{end_ts.date()} — download data first"
        )
    if payload.get("enforce_universe", True):
        assert_symbol_in_universe_at_start(data_dir, venue_symbol, start_ts, venue=venue)

    funding_df: pl.DataFrame | None = None
    mark_df: pl.DataFrame | None = None
    dividends: list[DividendAction] | None = None
    if is_futures_venue(venue):
        fdir = futures_symbol_dir(data_dir, venue_symbol)
        fp, mp = fdir / "funding.parquet", fdir / "mark_candles.parquet"
        funding_df = pl.read_parquet(fp) if fp.exists() else None
        mark_df = pl.read_parquet(mp) if mp.exists() else None
    elif is_equity_venue(venue):
        dividends = load_symbol_dividends(data_dir, venue_symbol, venue=venue)
    result, _strategy = run_nautilus_backtest_df(
        df, payload, funding_df=funding_df, mark_df=mark_df, dividends=dividends
    )
    return result
