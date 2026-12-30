"""Multi-contract unadjusted execution-replay rollover for dated CME/COMEX/NYMEX futures."""

from __future__ import annotations

import contextlib
from collections.abc import Sequence
from datetime import date, datetime
from decimal import Decimal
from typing import Any

import polars as pl
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.models import MakerTakerFeeModel, StandardMarginModel
from nautilus_trader.config import (
    DataEngineConfig,
    ExecEngineConfig,
    LoggingConfig,
    RiskEngineConfig,
)
from nautilus_trader.model.data import Bar, BarType
from nautilus_trader.model.enums import AccountType, BookType, OmsType, OrderSide, OrderType
from nautilus_trader.model.events import OrderFilled
from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue
from nautilus_trader.model.instruments import FuturesContract
from nautilus_trader.model.objects import Currency, Money, Quantity
from nautilus_trader.trading.config import StrategyConfig
from nautilus_trader.trading.strategy import Strategy

from nt_engine.bars import df_to_nautilus_bars_for_interval
from nt_engine.result import BacktestResult, FillHolder
from nt_engine.result_mapping import FillCaptureState, capture_fill_event, ns_to_utc_datetime
from nt_engine.rollover import ContractRollEntry, _sorted_schedule
from quant_engine.metrics import compute_metrics


class FuturesRollStrategyConfig(StrategyConfig, frozen=True):
    """Config placeholder for dated-futures execution-roll replay strategy."""


class FuturesRollStrategy(Strategy):  # type: ignore[misc]
    """Maintains signed contract exposure across rolls using unadjusted close-old/open-new legs."""

    def __init__(
        self,
        config: FuturesRollStrategyConfig,
        *,
        venue: Venue,
        quote_currency: str,
        contract_chain: Sequence[tuple[ContractRollEntry, FuturesContract, BarType]],
        target_qty: int = 1,
    ) -> None:
        super().__init__(config)
        if not contract_chain:
            raise ValueError("contract_chain must contain at least one dated futures contract")
        if target_qty == 0:
            raise ValueError("target_qty must be non-zero for FuturesRollStrategy")
        self._venue = venue
        self._quote_ccy = Currency.from_str(quote_currency.upper())
        self._chain = list(contract_chain)
        self._bar_type_to_idx = {bt: i for i, (_, _, bt) in enumerate(self._chain)}
        self._multipliers = {
            str(inst.id): inst.multiplier.as_decimal() for _, inst, _ in self._chain
        }
        self._target_qty = target_qty
        self._active_idx = 0
        self._entered_initial = False
        self._pending_roll_qty = 0
        self._rolled_from: set[int] = set()
        self._fill_state = FillCaptureState()
        self.recorded_points: list[tuple[datetime, Decimal, Decimal]] = []
        self._last_bar_ts: datetime | None = None
        self._last_bar_ts_init: int = -1
        self._submitted_on_last_bar = False

    @property
    def captured_fills(self) -> tuple[Any, ...]:
        return tuple(self._fill_state.fills)

    def _current_equity_and_cash(self) -> tuple[Decimal, Decimal]:
        acct = self.cache.account_for_venue(self._venue)
        cash = Decimal("0")
        if acct is not None:
            bal = acct.balance_total(self._quote_ccy)
            if bal is not None:
                cash = bal.as_decimal()
        eq_map = self.portfolio.equity(venue=self._venue)
        equity = eq_map[self._quote_ccy].as_decimal() if self._quote_ccy in eq_map else cash
        return equity, cash

    def _check_margin_for_open(self, inst: FuturesContract, price: Decimal, qty: int) -> None:
        acct = self.cache.account_for_venue(self._venue)
        free_bal = acct.balance_free(self._quote_ccy) if acct is not None else None
        free = free_bal.as_decimal() if free_bal is not None else Decimal("0")
        required = Decimal(abs(qty)) * price * inst.multiplier.as_decimal() * inst.margin_init
        if required > free:
            raise ValueError(
                f"Insufficient initial margin for {inst.id} qty={qty}: "
                f"required={required:.2f} > free={free:.2f}"
            )

    def _submit_market(self, inst_id: InstrumentId, side: OrderSide, qty: int) -> None:
        self._submitted_on_last_bar = True
        self.submit_order(self.order_factory.market(inst_id, side, Quantity.from_int(qty)))

    def _close_and_advance(self, idx: int, inst_id: InstrumentId) -> None:
        signed_qty = int(self.portfolio.net_position(inst_id))
        self._rolled_from.add(idx)
        if signed_qty != 0:
            close_side = OrderSide.SELL if signed_qty > 0 else OrderSide.BUY
            self._submit_market(inst_id, close_side, abs(signed_qty))
            self._pending_roll_qty = signed_qty
        self._active_idx = idx + 1

    def on_start(self) -> None:
        for _entry, _inst, bt in self._chain:
            self.subscribe_bars(bt)

    def on_bar(self, bar: Bar) -> None:
        idx = self._bar_type_to_idx.get(bar.bar_type)
        if idx is None:
            return
        bar_dt = ns_to_utc_datetime(int(bar.ts_event))
        bar_date: date = bar_dt.date()
        self._last_bar_ts = bar_dt
        self._last_bar_ts_init = int(bar.ts_init)
        self._submitted_on_last_bar = False
        entry, inst, _bt = self._chain[idx]
        price = bar.close.as_decimal()

        # Catch-up roll if front contract ended/gapped before its roll_date.
        while (
            idx > self._active_idx
            and self._active_idx < len(self._chain) - 1
            and bar_date >= self._chain[self._active_idx][0].roll_date
        ):
            cur_idx = self._active_idx
            self._close_and_advance(cur_idx, self._chain[cur_idx][1].id)

        if idx == self._active_idx:
            # Never open an already-expired/at-roll front contract.
            if (
                not self._entered_initial
                and idx < len(self._chain) - 1
                and bar_date >= entry.roll_date
            ):
                self._rolled_from.add(idx)
                self._active_idx = idx + 1
            elif not self._entered_initial:
                self._check_margin_for_open(inst, price, self._target_qty)
                side = OrderSide.BUY if self._target_qty > 0 else OrderSide.SELL
                self._submit_market(inst.id, side, abs(self._target_qty))
                self._entered_initial = True
            elif (
                idx < len(self._chain) - 1
                and idx not in self._rolled_from
                and bar_date >= entry.roll_date
            ):
                self._close_and_advance(idx, inst.id)
            elif self._pending_roll_qty != 0:
                self._check_margin_for_open(inst, price, self._pending_roll_qty)
                open_side = OrderSide.BUY if self._pending_roll_qty > 0 else OrderSide.SELL
                self._submit_market(inst.id, open_side, abs(self._pending_roll_qty))
                self._pending_roll_qty = 0

            equity, cash = self._current_equity_and_cash()
            if self.recorded_points and self.recorded_points[-1][0] == bar_dt:
                self.recorded_points[-1] = (bar_dt, equity, cash)
            else:
                self.recorded_points.append((bar_dt, equity, cash))

    def on_order_filled(self, event: OrderFilled) -> None:
        pos = self.cache.position(event.position_id) if event.position_id is not None else None
        equity, cash = self._current_equity_and_cash()
        mult = self._multipliers.get(str(event.instrument_id), Decimal("1"))
        capture_fill_event(self._fill_state, event, position=pos, cash_after=cash, multiplier=mult)
        if (
            self._submitted_on_last_bar
            and getattr(event, "order_type", None) == OrderType.MARKET
            and int(event.ts_event) == self._last_bar_ts_init
            and self.recorded_points
            and self._last_bar_ts is not None
        ):
            self.recorded_points[-1] = (self._last_bar_ts, equity, cash)


def run_dated_futures_roll_backtest(
    contracts: Sequence[tuple[ContractRollEntry, FuturesContract, pl.DataFrame]],
    *,
    run_id: str,
    interval: str,
    initial_cash: Decimal,
    quote_currency: str = "USD",
    target_qty: int = 1,
) -> tuple[BacktestResult, FuturesRollStrategy]:
    """Replay dated futures across explicit unadjusted close-old / open-new roll legs."""
    if not contracts:
        raise ValueError("Cannot run roll backtest with empty contracts list")
    seen_codes: set[str] = set()
    seen_ids: set[str] = set()
    for entry, inst, _df in contracts:
        code = entry.contract_code.strip().upper()
        inst_key = str(inst.id)
        if code in seen_codes:
            raise ValueError(f"Duplicate contract_code '{entry.contract_code}' in roll schedule")
        if inst_key in seen_ids:
            raise ValueError(f"Duplicate instrument_id '{inst_key}' in roll schedule")
        seen_codes.add(code)
        seen_ids.add(inst_key)
    by_code = {entry.contract_code: (entry, inst, df) for entry, inst, df in contracts}
    ordered = [
        by_code[entry.contract_code] for entry in _sorted_schedule([e for e, _, _ in contracts])
    ]
    venue = ordered[0][1].id.venue
    if any(inst.id.venue != venue for _, inst, _ in ordered):
        venues = sorted({str(inst.id.venue) for _, inst, _ in ordered})
        raise ValueError(f"All contracts in a roll chain must share one venue, got {venues}")
    quote_ccy = Currency.from_str(quote_currency.upper())

    engine = BacktestEngine(
        BacktestEngineConfig(
            trader_id=TraderId("FUTURES-ROLL-001"),
            logging=LoggingConfig(log_level="ERROR"),
            data_engine=DataEngineConfig(),
            risk_engine=RiskEngineConfig(bypass=False),
            exec_engine=ExecEngineConfig(),
            run_analysis=False,
        )
    )
    try:
        engine.add_venue(
            venue=venue,
            oms_type=OmsType.NETTING,
            account_type=AccountType.MARGIN,
            starting_balances=[Money(initial_cash, quote_ccy)],
            base_currency=quote_ccy,
            margin_model=StandardMarginModel(),
            fee_model=MakerTakerFeeModel(),
            book_type=BookType.L1_MBP,
            bar_execution=True,
            bar_adaptive_high_low_ordering=False,
        )
        chain: list[tuple[ContractRollEntry, FuturesContract, BarType]] = []
        for entry, inst, df in ordered:
            if df.is_empty():
                raise ValueError(f"Contract '{entry.contract_code}' has empty candle DataFrame")
            engine.add_instrument(inst)
            bt, bars = df_to_nautilus_bars_for_interval(
                df, inst.id, interval, inst.price_precision, inst.size_precision
            )
            engine.add_data(bars)
            chain.append((entry, inst, bt))

        strategy = FuturesRollStrategy(
            FuturesRollStrategyConfig(),
            venue=venue,
            quote_currency=quote_currency,
            contract_chain=chain,
            target_qty=target_qty,
        )
        engine.add_strategy(strategy)
        engine.run()

        fills = strategy.captured_fills
        metrics, equity_curve = compute_metrics(
            strategy.recorded_points, fills, initial_cash, asset_class="futures"
        )
        return (
            BacktestResult(
                run_id=run_id,
                state=FillHolder(fills=fills),
                metrics=metrics,
                equity_curve=equity_curve,
                funding_model="none",
                corporate_actions_model="none",
            ),
            strategy,
        )
    finally:
        with contextlib.suppress(Exception):
            engine.dispose()
