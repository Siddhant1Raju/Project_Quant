# Paper Trading, Orders & Execution Engine

This document details the Postgres-persisted Spot v1 `PaperBroker` (wrapping Python `FillCore`), order entry panel, risk management calculations, trading dialogs, and Backtester UI in Project Quant. There is no offline in-browser demo matching engine (`src/services/demo/` was retired in Phase 4).

---

## 1. Directory Structure

```
backend/src/brokers/               # PaperBroker + Live Binance, Security, Risk Guard & Phase 7 MT5 (<300 lines each)
├── adapter.py                     # Canonical BrokerAdapter Protocol & shared quote/symbol/order DTOs
├── paper.py                       # PaperBroker.apply_event_and_persist, place_market_order, close_position, modify_position
├── paper_state.py                 # LedgerState reconstruction from DB & WS entity synchronization
├── paper_queries.py               # Account, order, position, fill, closed-position & ledger DTOs
├── paper_brackets.py              # Live-tick SL/TP bracket evaluation through FillCore
├── credentials.py                 # Fernet encryption keyed by external 0600 master keyfile
├── risk_guard.py                  # Pre-trade notional limits, whitelist, UTC drawdown kill-switch & builtin lock
└── mt5_adapter.py                 # MT5BridgeAdapter connecting securely to authenticated Windows mt5_bridge/
mt5_bridge/                        # Standalone Windows MetaTrader 5 FastAPI bridge (<250 lines each)
├── app.py & auth.py               # Constant-time Bearer auth + /health, /account, /symbol, /quote, /bars, /orders, /cancel-all
└── gateway.py                     # MT5Gateway Protocol + RealMT5Gateway (Windows MetaTrader5; never fakes data)
backend/src/api/
├── routes_paper.py                # FastAPI /api/paper/* endpoints + /ws/market event publishing
├── routes_paper_helpers.py        # Request schemas, live price resolution & WS broadcast helpers
├── routes_backtests.py            # /api/backtests job queue, cancel & artifact endpoints
├── routes_research.py             # /api/research/{monte-carlo,efficient-frontier} endpoints
├── routes_scripts.py              # /api/scripts AST validate & CRUD endpoints
├── routes_futures.py              # /api/futures/{ingest,status} USDⓈ-M prerequisites endpoints
├── routes_live.py                 # /api/live/{credentials,risk-config,orders (GET history),kill-all} endpoints
├── routes_live_schemas.py         # Pydantic request/response contracts for live routes
├── routes_multi_asset.py          # /api/multi-asset/{sessions,alpaca/*,corporate-actions/*} endpoints
├── routes_mt5.py                  # /api/multi-asset/mt5/{connect,sync-symbol,orders,kill-all} endpoints
└── routes_multi_asset_schemas.py  # Pydantic schemas for Phase 7 Alpaca, corporate actions & MT5 routes
src/
├── pages/trading/order-panel/       # Right sidebar Spot v1 order entry panel (<300 lines each)
│   ├── OrderPanel.tsx               # Primary order entry coordinator (MARKET Spot v1)
│   ├── OrderPanelHeader.tsx         # Order header, symbol label, sound mute & 1-Click toggle
│   ├── OrderSideSelector.tsx        # Buy Spot LONG / Close Sell & Market v1 badge
│   ├── OrderQuantityInput.tsx       # Size input with ±0.01 steppers and quick lot presets
│   ├── OrderRiskAnalysis.tsx        # Spot v1 notional value, 10 bps taker fee & TP/SL summary
│   └── types.ts                     # Order form state models and validation types
├── pages/trading/backtester/        # Backtester, Trading Strategies, Research, Live & Multi-Asset UI (<300 lines each)
│   ├── BacktesterView.tsx           # Full-screen Backtester workspace header & panel host
│   ├── BacktesterPanel.tsx          # Backtester coordinator (keeps TradingStrategiesTab mounted via CSS hidden)
│   ├── BacktesterSidebar.tsx        # Internal left vertical section sidebar (Trading Strategies, Monte Carlo Simulation, Frontier, Risk Guard, Multi-Asset)
│   ├── useBacktestPoll.ts           # Shared run-polling hook with elapsed wall-clock timer
│   ├── CoverageBar.tsx              # Venue-aware local-data coverage banner (or compact icon + hover tooltip)
│   ├── DownloadProgress.tsx         # Per-month download job status chips (shared with data-manager)
│   ├── StrategyRunForm.tsx          # Compact strategy/interval/date/parameter launcher form
│   ├── BacktestResultsView.tsx      # Metrics cards, equity & drawdown SVGs, fills table & Monte Carlo
│   ├── MonteCarloView.tsx           # Trade reshuffle, block bootstrap & slippage fan/quantiles UI
│   ├── PortfolioFrontierPanel.tsx   # Multi-asset Efficient Frontier curve, calendar alignment & weights
│   ├── trading-strategies/          # Dedicated Trading Strategies workbench (split code/test + resizable chart preview)
│   │   ├── TradingStrategiesTab.tsx # Resizable horizontal split coordinator
│   │   ├── useStrategyWorkspace.ts  # Coordinates script editor, local instrument/params & polling
│   │   ├── useScriptEditor.ts       # Scripts CRUD, dirty state, AST validation & request-generation guards
│   │   ├── StrategyCodePane.tsx     # Select picker, New Template, read-only built-ins, Tab/dedent & Ctrl/Cmd+Enter, Validate AST
│   │   ├── PythonCodeEditor.tsx     # Token-themed VS Code-style Python editor with line numbers & synced scroll
│   │   ├── pythonTokenizer.ts       # Safe Python tokenizer (keywords, defs/calls, strings, numbers, comments)
│   │   ├── StrategyTestPane.tsx     # Venue-keyed instrument, interval, UTC dates, compact coverage status icon, sma_crossover fast/slow or JSON params, run status bar
│   │   ├── StrategyTradesSummary.tsx # Metrics strip + clickable artifacts.trades table (jumps chart preview)
│   │   ├── StrategyPreviewChart.tsx # Reuses mountPreviewChart + snapped BUY/SELL/CLOSE markers & maximize/minimize toggle
│   │   ├── strategyHelpers.ts       # snapTradesToBars (ISO→sec binary search), ms/sec helpers, params JSON & split clamping
│   │   ├── useResizableSplit.ts     # Pointer-capture resize handle (body select-none + localStorage)
│   │   └── starterStrategy.ts       # Vectorized generate_signals starter template
│   ├── LiveRiskOpsTab.tsx           # Futures data prerequisites, credentials, Risk Guard & Kill-All tab
│   ├── MultiAssetBridgeTab.tsx      # NY/FX session clocks, Alpaca IEX/SIP ingest & Windows MT5 controls
│   └── types.ts                     # Panel callback & marker props
├── services/api/
│   ├── backendClient.ts             # Core /api/paper, instruments, persistence & market requests
│   ├── backtestClient.ts            # /api/scripts, /api/backtests & /api/research clients
│   ├── liveClient.ts                # /api/futures & /api/live typed HTTP client
│   └── multiAssetClient.ts          # /api/multi-asset/* typed HTTP client
├── components/trading-dialogs/      # Confirmation & modification dialogs
│   ├── OrderConfirmDialog.tsx       # Safety confirmation modal before non-1-Click order submission
│   ├── OrderModifyDialog.tsx        # Legacy working-order dialog (Spot v1 MARKET executes immediately)
│   ├── PositionModifyDialog.tsx     # Re-export barrel for position-modify/PositionModifyDialog
│   └── position-modify/             # Position TP/SL and partial close tabs
│       ├── PositionModifyDialog.tsx # Modal coordinator
│       ├── ModifyTpSlTab.tsx        # Price input & breakeven shortcut for TP and SL
│       ├── PartialCloseTab.tsx      # Partial quantity close (25/50/75/100%) via PaperBroker
│       └── types.ts                 # Form data contracts
└── pages/trading-page/
    └── useTradingActions.ts         # Hook bridging UI actions to FastAPI /api/paper/* & dialogs
```

---

## 2. Spot v1 `PaperBroker` & `FillCore` Execution

All paper trades execute server-side in FastAPI (`/api/paper/orders`, `/api/paper/positions/{id}/close`, `/api/paper/positions/close-all`, `/api/paper/positions/{id}`), delegating strictly to Phase 2's pure `FillCore` (`apply_execution_event(state, event, instrument)`):

1. **Order Placement (`POST /api/paper/orders`)**:
   - Spot v1 accepts `MARKET` orders only (`BUY` to open/add to a Spot long position; `SELL` to partially/fully close an existing long position). Shorting and unbacked `LIMIT`/`STOP` order types are rejected by both UI and `FillCore`.
   - Live price resolves from `/ws/market` active quote (`ask` for `BUY`, `bid` for `SELL`), active candle close, or latest 1m Parquet bar.
   - `PaperBroker` persists `OrderRow`, `FillRow`, updated `AccountRow.cash`, `LedgerEntryRow` movements (`fill_buy`/`fill_sell` + `fee`), and creates/updates/deletes `PositionRow` in Postgres, then broadcasts `OrderFilled`, `PositionOpened`/`PositionUpdated`/`PositionClosed`, and `EquityUpdated` on `/ws/market`.
2. **Partial Close & Brackets (`close_position`, `modify_position`, `evaluate_tick_brackets`)**:
   - `POST /api/paper/positions/{id}/close` supports partial closes (defaulting to full `pos.qty`), preserving `avg_entry` and `SL`/`TP` brackets on remaining shares.
   - `PATCH /api/paper/positions/{id}` updates open `sl_price`/`tp_price`.
   - Live bid ticks from `MarketWsHub` invoke `evaluate_tick_brackets`, triggering `FillCore` with `source="sl_hit"` or `"tp_hit"` on Postgres positions.

---

## 3. Spot v1 Position & Risk Accounting

- **Spot Long Notional (1x)**: $\text{Notional} = \text{Price} \times \text{Quantity}$ (no synthetic 100x FX leverage).
- **Estimated Taker Fee**: $\text{Fee} = \text{Notional} \times \frac{10}{10000}$ (`taker_fee_bps = 10` per Binance Spot spec, plus `1 bps` adverse slippage).
- **Unrealized PnL (Spot Long)**: $(\text{Mark Price} - \text{Entry Price}) \times \text{Quantity}$.
- **Equity & Available Cash**: $\text{Equity} = \text{Cash} + \sum (\text{Qty} \times \text{Mark Price})$, displayed against Spot available USDT cash.

---

## 4. Order Entry, Trading Dialogs & Backtester UI

1. **Spot v1 Order Entry (`src/pages/trading/order-panel/`)**:
   - `OrderSideSelector.tsx`: `BUY` / `SELL` Spot toggle paired with a single `MARKET` button (`Order Type (Spot 1× Long-Only)`).
   - `OrderRiskAnalysis.tsx`: Displays `Spot Notional (1×)` and `Est. Taker Fee` (10 bps) alongside SL/TP projection.
2. **Trading Dialogs (`src/components/trading-dialogs/`)**:
   - `PositionModifyDialog.tsx` (`ModifyTpSlTab`, `PartialCloseTab`) and `OrderConfirmDialog.tsx` operate directly against `/api/paper/*` through `backendClient.ts` using Spot `1×` notional/fee math.
3. **Backtester, Research & Script Editor UI (`src/pages/trading/backtester/`, full-screen view opened from the full-height left workspace rail)**:
   - The left rail (`LeftSidebar.tsx` + `useWorkspaceMode.ts`, rendered at page level in `TradingPage` so it extends to the top) holds the candlestick (Live Chart), download arrow (**Download Data**, `DataManagerView.tsx`), and flask (`BacktesterView.tsx`) buttons; `BacktesterView` shows the top header (`Backtester` and subtitle) over `BacktesterPanel.tsx`'s two-column layout (`BacktesterSidebar.tsx` vertical section sidebar for `Trading Strategies`, `Monte Carlo Simulation`, `Efficient Frontier`, `Futures & Risk Guard`, and `Multi-Asset & MT5`, plus the right content pane with a local-data-only instrument picker backed by `dataApi.getInventory()` inside `Monte Carlo Simulation` and venue-aware `CoverageBar.tsx`). Backtester was removed from the bottom panel tabs.
   - **Local data only**: `CoverageBar` compares downloaded months (`GET /api/data/coverage?symbol=&venue=`) with the selected start/end window (1m partitions win, else direct-interval partitions — same rule as `load_candles`). `POST /api/backtests` returns `409 NO_LOCAL_DATA` with `missing_months` when coverage is incomplete (both `ready` and mutable current-month `partial` partitions count); the fenced worker `job_runner.py` never calls live REST, and research jobs (`research_runner.py`) disable REST fallback too. An incomplete window is blocked in the UI with a "Download Data" hint.
   - **Multi-source data downloads & uploads**: Handled from the dedicated **Download Data** workspace tab (`src/pages/trading/data-manager/`). `DownloadBox.tsx` + `useDownloadJob.ts` post `{symbol, venue, interval, start_month, end_month, force}` to `POST /api/data/download` (Binance Vision, Yahoo Finance `1d`/`1h`/`30m`/`15m`/`5m`/`1m`, Alpaca Stocks, Dukascopy FX), poll `GET /api/data/download/{job_id}` every 700 ms, support cancellation (`POST /api/data/download/{job_id}/cancel`), and render per-month chips (`DownloadProgress.tsx`). `UploadBox.tsx` handles two-step raw binary CSV/TSV/Parquet/ZIP imports, and `DataInventoryTable.tsx` displays a searchable library keyed by `venue + venue_symbol`.
   - Fetches built-in & custom strategies from `GET /api/scripts`. The dedicated **Trading Strategies** section (`trading-strategies/`, kept mounted via CSS `hidden` across sidebar switches) replaces the old modal: built-in Nautilus `on_bar` scripts are read-only viewers, while `New Template` loads the vectorized `generate_signals(df, params)` template for AST validation and CRUD (`/api/scripts/validate`, `POST/PUT/DELETE /api/scripts`, locked while a run for that script is `queued`/`running`) gated by `quant_sdk/safety.py` and sandbox `RLIMIT_CPU`/`RLIMIT_AS`/byte-cap limits in `worker/sandbox.py`. Dirty custom scripts show **`Save & Test`** (`Ctrl/Cmd+Enter` shortcut), `sma_crossover` exposes `fast`/`slow` inputs while `ema_cross_4` and custom scripts use validated JSON params, and the resizable bottom chart preview reuses `mountPreviewChart` with binary-search snapped `BUY`/`SELL`/`(close)` markers and click-to-jump trade rows (`artifacts.trades`).
   - Submits backtest (`POST /api/backtests`) and Phase 5 research jobs (`POST /api/research/monte-carlo` with seeded `numba`-accelerated `trade_reshuffle` / `block_bootstrap` / `slippage_sensitivity` across 1k–10k paths; `POST /api/research/efficient-frontier` via `duckdb` Parquet UTC-day SQL `INNER JOIN` + `scipy.optimize.minimize` SLSQP) onto the shared fenced `backtest_runs` Postgres worker queue (`job_type` column added in `0002_phase5_research_jobs`).
   - Clicking `Markers On` / `Markers Off` toggles B/S fill markers on the candle chart via `src/pages/trading/chart/useBacktestMarkers.ts` without modifying `priceScale("right").autoScale`, `timeScale.rightOffset`, visible logical range, or chart `colors`.

---

## 5. Python `FillCore`, Research Lab, Backtest Engine & Causal `quant_sdk`

(`backend/src/quant_engine/execution/`, `backend/src/quant_engine/research/`, `backend/src/quant_engine/backtest/`, `backend/src/quant_sdk/`):
- **Pure Event-Driven `FillCore` (`execution/fill_core.py`, `execution/filters.py`)**: Used by `PaperBroker` (manual Spot v1 trading): `apply_execution_event(state, event, instrument) -> FillOutcome` (`spot_long_only` v1) using `Decimal` exclusively (`ROUND_DOWN` `qty` to `step_size`, adverse tick rounding to `tick_size`, `MIN_NOTIONAL` guard, `taker_fee_bps=10`, `slippage_bps=1` charged in quote `USDT`). Partial closes preserve `avg_entry` and remaining `SL`/`TP`.
- **Monte Carlo (`research/monte_carlo.py`)**: Seeded `default_rng(seed)` + `@njit` path metrics across 1k–10k paths (`trade_reshuffle`, `block_bootstrap`, `slippage_sensitivity` defaulting to `base_slippage_bps=0.0` to match Nautilus runs) producing quantiles, drawdown risk, ruin probability, fan curve, and slippage sweep.
- **Efficient Frontier (`research/efficient_frontier.py`)**: `load_multi_asset_daily_returns()` runs DuckDB `SET TimeZone = 'UTC'` SQL joins over multi-asset Parquet archives; `run_efficient_frontier()` computes analytical annualized mean/covariance and SciPy SLSQP Min-Variance, Max-Sharpe ($\sqrt{365}$), Equal-Weight, frontier curve, and random simplex cloud.
- **Metrics (`metrics.py`)**: Asset-class-aware annualized Sharpe on daily UTC returns (`annualization_days`: `252` equities, `260` FX/CFD/futures/commodities, `365` crypto; `risk_free=0`), max drawdown, pro-rata entry-fee allocation across partial closes and reversals (with orphan-close isolation) for win rate and profit factor.
- **Custom Script Safety (`quant_sdk/`)**: AST module allowlist + lookahead tripwire (`safety.py`), dependency-free vectorized prefix-truncation canary (`canary.py`), survivorship checks (`backtest/universe.py`), and `quant backtest` CLI (backed by `nt_engine`) saving artifacts under `data/backtests/{run_id}/`.
- **Database Migrations**: `0001..0007` (`0005` uses `batch_alter_table` for SQLite compatibility; `0006_scope_fill_trade_id` scopes `uq_fills_exchange_trade` to `(account_id, instrument_id, exchange_trade_id)` with duplicate-check downgrade guard; `0007_scope_reconcile_cid` scopes `live_order_reconciliations` uniqueness to `(account_id, client_order_id)`).
- **NautilusTrader Engine (`backend/src/nt_engine/`, default & only backtest engine post-Phase 2 cutover)**:
  - Pinned to `nautilus_trader==1.231.0` (Python 3.12 lock-in). Modules (<300 lines each): `timeframes.py`, `venues.py`, `instruments.py` (normalizing `Numeric(20,10)` trailing zeros; `CryptoPerpetual` / `CurrencyPair`), `bars.py` (`ts_event` open ns, `ts_init` close ns, exact instrument precisions), `result.py` (minimal `BacktestResult` + `BacktestResultLike` `Protocol`), `result_mapping.py` (captures `OrderFilled` events into canonical `quant_engine.execution.types.FillRecord` with `is_close` and legacy gross `realized_pnl` semantics: `0` on entry, `delta_rpnl + fee` on close), `strategies/{base,sma_crossover,ema_cross_4,signal_replay}.py`, and `runner.py` (`add_venue` before `add_instrument`; multi-currency `CASH` with `base_currency=None` for spot `CurrencyPair`; `MARGIN` + `LeveragedMarginModel` for `binance_futures`).
  - **Backtest Risk, Slippage & Built-in Validate**: Both `runner.py` and `futures_roll_exec.py` run with `RiskEngineConfig(bypass=False)`. Backtests record `fee_slippage_model.slippage_bps="0"` truthfully (Nautilus bar-execution supports optional `OneTickSlippageFillModel()` via `params.slippage_mode="one_tick"`, with dynamic `tick_size / price` sizing buffer forwarded through all 3 built-in strategies and a 5 bps fallback buffer when `pct_cash >= 1.0`). `FundingModule` logs warnings and increments `missing_mark_warnings` when settling coarse (`>8h`) or multi-event bars lacking `mark_price`. `StrategyCodePane.tsx` sends `script_id` to `POST /api/scripts/validate` and verifies read-only built-in script hashes.
  - **Perpetual Funding (`nt_engine/funding.py`, Phase 1.5)**: `FundingModule(SimulationModule)` settles preloaded `funding.parquet` rates inside `pre_process(Bar)` (before `on_bar` and `on_order_filled`) via `self.exchange.adjust_account(Money(...))` (long pays positive rate, short receives; flat skipped; duplicate/null timestamps sanitized; each timestamp settled once against the held position with `bar.close` fallback; quantum derived from `quote_currency.precision`; implements `log_diagnostics(logger)` and `reset()`). `runner.py` auto-loads `data/futures/um/{venue_symbol}/funding.parquet` (and optional `mark_candles.parquet` fallback) on `binance_futures` and reports `funding_model="simulation_module"` (or `"none"` when absent) in `manifest.json`.
  - **Artifact & Metrics Contract**: `FillRecord.is_close: bool = False` is written as the 15th key in `trades.json` (`artifacts.py` accepts `BacktestResultLike`). Both `FillCore._apply_sell` (PaperBroker) and Nautilus (`result_mapping.py`, including single-fill NETTING reversal closed-leg gross PnL calculation) explicitly set `is_close`. Both `metrics.py` and `worker/research_runner.py` count closing trades via `is_close` (fallback `realized_pnl != 0` only for older artifacts missing the key) rather than `side == "SELL"`. `SignalReplayStrategy` ignores non-finite/non-positive SL/TP values, cancels sibling resting orders when a position closes flat, and `QuantBaseStrategy` only refreshes `recorded_points[-1]` on bar-close `MARKET` fills (never intrabar SL/TP fills). `allow_short=True` is rejected on spot `CASH` venues, and futures sizing multiplies free margin by `leverage`.
  - **Stocks Spot & Dividends (`nt_engine/dividends.py`, Phase 4A)**: `build_equity` constructs whole-share `Equity` instruments (`USD`/`INR` single-currency `CASH` account, `lot_size=1`, `size_precision=0`, honoring configured `maker_fee`/`taker_fee`) for `alpaca_stocks` and `yahoo` (`asset_class` gated to equities only; `.NS`/`.BO` infer `INR` when `quote_asset` is omitted). `DividendModule(SimulationModule)` credits held long shares inside `pre_process(Bar)` when `bar.ts_event >= ex_date` (buying at `ex_date - 1` close receives; selling at `ex_date - 1` close skips) from `data/corporate_actions/{SYMBOL}.json` using `quote_currency.precision`, reporting `corporate_actions_model="dividend_module"` (or `"none"`) in `manifest.json`. `bars.py` sanitizes non-finite/negative volume to `0`. `multiplier` is plumbed through `runner.py` and all three built-in strategies into `_calc_affordable_qty`.
  - **Futures Contracts, Rollover & Multiplier RiskGuard (`nt_engine/{venues,instruments,runner,rollover,futures_roll_exec,live_guard,live_node}.py`, `api/routes_backtests.py`, `worker/supervisor.py`, `brokers/risk_guard.py`, Phase 4B)**: `venues.py` adds `cme`/`comex`/`nymex` (`is_dated_futures_venue`, keeping `is_futures_venue` scoped to `binance_futures` perps); `routes_backtests.py` gates on `SUPPORTED_BACKTEST_VENUES` and `worker/supervisor.py` forwards optional dated-futures metadata (`expiration_ns`, `activation_ns`, `multiplier`, `underlying`, `margin_init`, `margin_maint`) from `extra_json`/`params_json`. `build_futures_contract` and `build_instrument_from_payload` construct concrete dated `FuturesContract` instruments (finite positive `multiplier`/`margin_init`/`margin_maint`, non-bool `activation_ns < expiration_ns`, integer `lot_size >= 1`, `exchange`, `maker_fee`/`taker_fee`; `expiration_ns` required; explicit `asset_class` not masked). `runner.py` runs dated futures under `AccountType.MARGIN` + `StandardMarginModel` + whole-contract sizing + `allow_short=True` (defaulting `min_notional` to `"0"` and capping sizing leverage to `1 / margin_init`) without loading Binance `funding.parquet`; `SignalReplayStrategy` parses signals safely via `_parse_signal_int` (rejecting `None`/`bool`/`NaN`/`"1.0"`) and supports `allow_short=True` with post-fill SL/TP brackets for both long and short entries. `nt_engine/rollover.py` provides deterministic `resolve_roll_date`, `active_contract_at`, case-insensitive live `check_live_roll_alert` (`alert_only` policy with distinct overdue messaging), and signal-only `build_panama_adjusted_series` / `build_ratio_adjusted_series` (UTC-aware check, missing-contract boundary isolation, active tail preserved, `max_roll_gap` check, positive-price check on ratio mode). `nt_engine/futures_roll_exec.py` (`run_dated_futures_roll_backtest` / `FuturesRollStrategy`) replays multi-contract dated futures in one `BacktestEngine` using explicit unadjusted close-old / open-new market legs with duplicate/venue/initial-margin validation, catch-up rollover (never opening past `roll_date`), and same-bar fee refresh on `recorded_points`. `validate_pre_trade_risk`, `compute_live_position_notional`, `validate_live_order`, `validate_live_order_list`, `attach_live_guards`, and `live_node.py` enforce `multiplier > 0` so futures notional checks compute `qty * price * multiplier`.
  - **Known Gaps (documented in `manifest.json`)**: `liquidation_model="none"` on low-level `BacktestEngine`, and signal-bar-close fills (vs legacy `t+1` open).
  - **Worker/API Plumbing**: `BacktestRunRow.engine` defaults to `"nautilus"` (`routes_backtests.py` rejects `"legacy"`). The legacy backtest engine (`backtest/{engine,futures_engine,causality}.py`) and `quant_sdk/{strategy,context,strategies/sma_crossover}.py` were deleted in Phase 2 (`quant_engine/execution/*` stays intact for manual `PaperBroker`). `api/routes_scripts.py` skips AST validation when `script_id` refers to a built-in script, and `StrategyCodePane.tsx` displays built-ins read-only while defaulting new custom scripts to the vectorized template.

---

## 6. Phase 6 USDⓈ-M Futures, Risk Guard & Live Binance Execution (`brokers/`, `api/routes_live.py`)

- **USDⓈ-M Futures Ingestion (`quant_engine/data/futures_data.py`, `futures_brackets.py`)**:
  - Ingests `/fapi/v1/fundingRate`, `/fapi/v1/markPriceKlines`, `/fapi/v1/premiumIndexKlines`, and tiered maintenance-margin brackets atomically under `data/futures/um/{venue_symbol}/` (`assert_futures_prerequisites` still guards direct/legacy ingestion checks; `nt_engine` uses `funding.parquet` automatically when present and skips missing optional files with `funding_model="none"`).
- **Encrypted Credentials & Pre-Trade Risk Guard (`brokers/credentials.py`, `brokers/risk_guard.py`)**:
  - `BrokerCredentialRow` stores Fernet-encrypted payloads keyed from a `0600` master keyfile outside the repository (`QUANT_MASTER_KEY_FILE`, default `~/.config/project_quant/master.key`), never leaking secrets to HTTP responses or subprocesses.
  - `validate_pre_trade_risk` enforces `max_order_notional`, `max_position_notional`, symbol whitelist, automatic UTC daily drawdown kill-switch engagement, and strict **built-in/vetted scripts only** execution in live mode (`allow_custom_scripts_live=False`).
- **Live Control Routes (`api/routes_live.py`, `api/routes_futures.py`)**:
  - Phase 3.5 deleted the legacy manual Binance REST modules (`brokers/binance_live.py`, `brokers/binance_signing.py`) and routes (`POST /api/live/orders`, `POST /api/live/reconcile`, `GET /api/live/clock-check`) after the Binance USD-M DEMO smoke test verified real numeric trade IDs, fees, realized PnL, Postgres mirroring, and WS relay. All live exchange execution goes through NautilusTrader `TradingNode`.
  - Surviving routes: `GET/PUT /api/live/risk-config`, `GET/POST/DELETE /api/live/credentials`, `GET /api/live/orders` (read-only historical `LiveOrderReconciliationRow` records), and `POST /api/live/kill-all` (commits `kill_switch_active=True` first, cancels local `placed`/`unknown` rows, signals `live_supervisor.request_stop_for_account`, and returns `{"kill_switch_active", "node_notified", "local_records_canceled"}`).
  - Exposed in the UI via `src/services/api/liveClient.ts` and `src/pages/trading/backtester/LiveRiskOpsTab.tsx`.
- **NautilusTrader Live Node (Phase 3: `nt_engine/{live_node,live_supervisor,live_guard,persistence,ws_bridge}.py`, `api/routes_live_strategy.py`)**:
  - Separate detached subprocess (`python -m nt_engine.live_node --run-id <id> --stop-file <path>`) using `TradingNode` with `BinanceLiveDataClientFactory` / `BinanceLiveExecClientFactory`, `BinanceEnvironment.DEMO` default, shared `BinanceInstrumentProviderConfig(load_all=False, load_ids=frozenset({nt_inst_id}))` on **both** data and execution clients (required so `ORDER_TRADE_UPDATE` emits real Binance numeric trade IDs and commissions instead of inferred reconciliation fills), in-memory `CacheConfig(database=None)`, `LiveExecEngineConfig(reconciliation=True)`, and `LiveRiskEngineConfig(max_notional_per_order={inst_id: max(1, int(limit))})`. Managed by `LiveNodeSupervisor` (PID file with Linux zombie check + stop flag, no-op on terminal rows + exit/SIGKILL health reconciliation into `live_strategy_runs`). Defaults to dedicated `DEFAULT_LIVE_ACCOUNT_ID` (`...0002`, isolated from `PaperBroker`). Polls `stop_file` and `kill_switch_active` every 1s (canceling open orders before `stop_async()` + awaiting `run_task`), and propagates `node.run_async()` exceptions to `status="failed"`.
  - **RiskGuard (`brokers/risk_guard.py`, `nt_engine/live_guard.py`)**: Enforces `assert_live_script_allowed` unconditionally when `script_id` is passed, rejects `reference_price <= 0`, validates both `submit_order` and `submit_order_list` entry legs using signed `net_position * reference_price` with `bidirectional=True`, and polls `kill_switch_active` / stop flag on both `on_bar` and the 1s node loop (`POST /api/live/kill-all` also calls `request_stop_for_account`).
  - **Idempotent Direction-Aware Persistence & Loopback WS Relay**: `nt_engine/persistence.py` checks `exchange_trade_id` before creating/mutating `OrderRow` (so partial-fill & crash-restart replays never double-count `filled_qty`), persists enum `.name` strings (`MARKET`/`LIMIT`/`STOP_MARKET`), computes gross close `realized_pnl` from the persisted `positions` row via `live_close_realized_pnl` (so a closing fill after a crash-restart still records PnL instead of 0; falls back to `strategy.captured_fills[-1]` only when no DB position exists — keeping daily drawdown kill-switch accurate), converts float `Position.avg_px_open` safely to `Decimal`, handles `LONG↔SHORT` reversals in `PositionRow`, and exposes direction-aware DTO mappers (with leverage) for `GET /api/live/account`. `async def POST /api/live/ws-relay` verifies socket peer IP (`127.0.0.1`/`::1`), `channel in {"orders", "positions", "account"}`, and `secrets.compare_digest(token, ws_relay_token)` (`0600` token file created via `os.open` or `QUANT_WS_RELAY_TOKEN`) before publishing on the event loop to `MarketWsHub`.
  - **API & UI**: `POST /api/live/strategy`, `POST /api/live/strategy/{id}/stop`, `GET /api/live/strategy[/{id}]`, `GET /api/live/account`, `POST /api/live/ws-relay`, surfaced via `liveClient.ts` and the Nautilus Live Node card in `LiveRiskOpsTab.tsx`.
  - **IBKR Live Adapter Wrapper (`nt_engine/adapters/ibkr.py`, `backend/pyproject.toml` `[ibkr]` extra, Phase 4C)**: Optional extra pins `nautilus_trader[ib]==1.231.0` (`nautilus-ibapi==10.45.1`, `protobuf==5.29.6`, `defusedxml`) so crypto-only installs stay clean. `resolve_ibkr_connection` defaults omitted `mode` to `"paper"` (port `4002`), requires both `mode="live"` and `IBKR_MODE=live` for live mode, rejects non-mode/custom ports unless `allow_custom_port=True`, requires strict alphanumeric `account_code` / non-empty `host` / strict bool `use_rth`, and validates `client_id` in `1..999` (rejecting `bool`/`float`/`None`). `allocate_ibkr_client_id` checks contiguous band overlap (including string IDs and Nautilus's `+4` error-326 fallback band) across active `ibkr` runs using Postgres `pg_advisory_xact_lock(749401)`. `resolve_live_account_id` / `ensure_ibkr_account_row` isolate accounts (`<=64` chars, no `:`) via savepoint + `IntegrityError` re-fetch without committing caller transactions (callers must provision futures-sized `RiskGuardConfigRow` explicitly). `build_ibkr_node_configs` requires non-empty `load_ids`/`load_contracts` and lazily imports Nautilus IBKR configs/factories with an actionable `--extra ibkr` error when missing (`live_node.py` / `routes_live_strategy.py` IBKR dispatch & paper Gateway `4002` smoke test pending).
