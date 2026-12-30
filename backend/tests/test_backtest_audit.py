"""Regression tests covering all cross-phase backtest & multi-asset accounting audit fixes."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import polars as pl
import pytest
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import MakerTakerFeeModel, StandardMarginModel
from nautilus_trader.config import LoggingConfig, RiskEngineConfig
from nautilus_trader.model.enums import AccountType, BookType, OmsType, OrderSide
from nautilus_trader.model.identifiers import TraderId, Venue
from nautilus_trader.model.objects import Currency, Money, Quantity
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from api.routes_backtests import _missing_local_months
from nt_engine.bars import df_to_nautilus_bars_for_interval
from nt_engine.futures_roll_exec import run_dated_futures_roll_backtest
from nt_engine.instruments import build_futures_contract
from nt_engine.rollover import ContractRollEntry
from nt_engine.runner import run_nautilus_backtest_df
from nt_engine.strategies.base import QuantBaseStrategy
from quant_engine.data import DataManifestEntry, DataManifestFile
from quant_engine.db.importer import seed_builtin_scripts
from quant_engine.db.models import Base, PythonScriptRow
from quant_engine.research.monte_carlo import compute_slippage_sensitivity


def _bars(start: date, closes: list[float], volume: float = 1000.0) -> pl.DataFrame:
    ts = [
        datetime(start.year, start.month, start.day, tzinfo=UTC) + timedelta(days=i)
        for i in range(len(closes))
    ]
    return pl.DataFrame(
        {
            "ts": ts,
            "open": closes,
            "high": [c + 2.0 for c in closes],
            "low": [c - 2.0 for c in closes],
            "close": closes,
            "volume": [volume] * len(closes),
        }
    ).with_columns(pl.col("ts").cast(pl.Datetime("ms", "UTC")))


def test_seed_builtin_scripts_includes_ema_cross_4() -> None:
    engine = create_engine("sqlite:///:memory:")
    Base.metadata.create_all(engine)
    sf = sessionmaker(bind=engine)
    with sf() as session:
        added = seed_builtin_scripts(session)
        session.commit()
        assert added >= 2
        assert session.get(PythonScriptRow, "sma_crossover") is not None
        assert session.get(PythonScriptRow, "ema_cross_4") is not None


def test_slippage_sensitivity_handles_short_closes_and_multiplier() -> None:
    trades = [
        {
            "side": "SELL",
            "is_close": False,
            "raw_price": "100",
            "qty": "10",
            "notional": "1000",
            "fee": "1.0",
            "realized_pnl": "0",
        },
        {
            "side": "BUY",
            "is_close": True,
            "raw_price": "90",
            "qty": "10",
            "notional": "900",
            "fee": "0.9",
            "realized_pnl": "100",
        },
    ]
    curve = compute_slippage_sensitivity(
        trades, initial_cash=10000.0, base_slippage_bps=1.0, grid_bps=[1.0]
    )
    assert curve[0]["final_equity"] == 10098.1
    assert curve[0]["net_pnl"] == 98.1


def test_result_mapping_applies_multiplier_on_netting_reversal_and_notional() -> None:
    es = build_futures_contract(
        contract_code="ESH25",
        exchange="CME",
        underlying="ES",
        asset_class="commodity",
        currency="USD",
        tick_size=Decimal("0.25"),
        multiplier=Decimal("50"),
        activation_ns=0,
        expiration_ns=1_800_000_000_000_000_000,
        fee_bps=Decimal("1"),
    )
    df = _bars(date(2025, 3, 1), [6000.0, 6010.0, 6020.0])
    bt, bars = df_to_nautilus_bars_for_interval(
        df, es.id, "1d", es.price_precision, es.size_precision
    )
    eng = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("T-REV"),
            logging=LoggingConfig(log_level="ERROR"),
            risk_engine=RiskEngineConfig(bypass=True),
            run_analysis=False,
        )
    )
    eng.add_venue(
        venue=Venue("CME"),
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN,
        starting_balances=[Money(Decimal("100000"), Currency.from_str("USD"))],
        base_currency=Currency.from_str("USD"),
        margin_model=StandardMarginModel(),
        fee_model=MakerTakerFeeModel(),
        book_type=BookType.L1_MBP,
        bar_execution=True,
    )
    eng.add_instrument(es)
    eng.add_data(bars)

    from nautilus_trader.trading.config import StrategyConfig

    class RevStrat(QuantBaseStrategy):
        def __init__(self) -> None:
            super().__init__(
                StrategyConfig(),
                venue=Venue("CME"),
                instrument_id=es.id,
                bar_type=bt,
                quote_currency="USD",
                size_precision=0,
                size_increment=Decimal("1"),
                min_notional=Decimal("0"),
                taker_fee_rate=Decimal("0.0001"),
                multiplier=Decimal("50"),
            )

        def on_bar(self, bar) -> None:  # type: ignore[no-untyped-def]
            self._bar_index += 1
            self._record_bar_equity(bar)
            if self._bar_index == 0:
                self.submit_order(
                    self.order_factory.market(es.id, OrderSide.BUY, Quantity.from_int(2))
                )
            elif self._bar_index == 1:
                self.submit_order(
                    self.order_factory.market(es.id, OrderSide.SELL, Quantity.from_int(4))
                )
            elif self._bar_index == 2:
                self.submit_order(
                    self.order_factory.market(es.id, OrderSide.BUY, Quantity.from_int(2))
                )

    strat = RevStrat()
    eng.add_strategy(strat)
    eng.run()
    eng.dispose()

    fills = strat.captured_fills
    assert len(fills) == 3
    # Fill 2 reverses LONG 2 @ 6000 -> SHORT 2 @ 6010 with multiplier=50.
    assert fills[1].realized_pnl == Decimal("1000.00")
    assert fills[1].notional == Decimal("1202000.00")
    assert fills[2].notional == Decimal("602000.00")


def test_missing_local_months_matches_load_candles_1m_global_rule() -> None:
    manifest = DataManifestFile(entries={})
    for tf, mon in (("1m", "2025-01"), ("1d", "2025-01"), ("1d", "2025-02"), ("1d", "2025-03")):
        key = DataManifestFile.key_for("yahoo", "AAPL", tf, mon)
        manifest.entries[key] = DataManifestEntry(
            venue="yahoo",
            venue_symbol="AAPL",
            interval=tf,
            month=mon,
            path=f"{mon}.parquet",
            sha256="a" * 64,
            bar_count=10,
            first_bar_ts=0,
            last_bar_ts=1000,
            gap_count=0,
            status="ready",
        )
    # load_candles picks 1m globally when ANY 1m partition exists -> Feb/Mar must report missing.
    assert _missing_local_months(
        manifest, "yahoo", "AAPL", "1d", ["2025-01", "2025-02", "2025-03"]
    ) == ["2025-02", "2025-03"]
    # Pure direct-tf coverage (no partial 1m) succeeds cleanly.
    assert _missing_local_months(manifest, "yahoo", "AAPL", "1d", ["2025-02", "2025-03"]) == []


def test_roll_recorded_points_strictly_increasing_and_ema4_rejects_short() -> None:
    e1 = ContractRollEntry(
        "ESH25",
        "ES",
        "CME",
        "commodity",
        date(2025, 3, 20),
        date(2025, 3, 21),
        date(2025, 3, 16),
        Decimal("50"),
    )
    e2 = ContractRollEntry(
        "ESM25",
        "ES",
        "CME",
        "commodity",
        date(2025, 6, 19),
        date(2025, 6, 20),
        date(2025, 6, 15),
        Decimal("50"),
    )
    i1 = build_futures_contract(
        contract_code="ESH25",
        exchange="CME",
        underlying="ES",
        asset_class="commodity",
        currency="USD",
        tick_size=Decimal("0.25"),
        multiplier=Decimal("50"),
        activation_ns=0,
        expiration_ns=1_800_000_000_000_000_000,
        fee_bps=Decimal("1"),
    )
    i2 = build_futures_contract(
        contract_code="ESM25",
        exchange="CME",
        underlying="ES",
        asset_class="commodity",
        currency="USD",
        tick_size=Decimal("0.25"),
        multiplier=Decimal("50"),
        activation_ns=0,
        expiration_ns=1_800_000_000_000_000_000,
        fee_bps=Decimal("1"),
    )
    df1 = _bars(date(2025, 3, 15), [6000.0, 6005.0])
    df2 = _bars(date(2025, 3, 16), [6015.0, 6020.0])
    _res, strat = run_dated_futures_roll_backtest(
        [(e1, i1, df1), (e2, i2, df2)],
        run_id="roll-uniq",
        interval="1d",
        initial_cash=Decimal("100000"),
    )
    ts_list = [p[0] for p in strat.recorded_points]
    assert len(ts_list) == len(set(ts_list))
    assert ts_list == sorted(ts_list)

    with pytest.raises(ValueError, match="ema_cross_4 does not support allow_short"):
        run_nautilus_backtest_df(
            _bars(date(2025, 3, 1), [100.0 + i for i in range(40)]),
            {
                "run_id": "ema4-short",
                "venue": "binance_futures",
                "venue_symbol": "BTCUSDT",
                "interval": "1d",
                "script_id": "ema_cross_4",
                "tick_size": "0.01",
                "step_size": "0.001",
                "min_notional": "5",
                "initial_cash": "10000",
                "params": {"allow_short": True},
            },
        )
