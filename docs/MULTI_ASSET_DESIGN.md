# Multi-Asset Design Gate — Project Quant (Phase 4)

> **Status**: Phase 4A (`Equity` + `DividendModule`), Phase 4B (`FuturesContract` + `cme`/`comex`/`nymex` + `runner.py` + `futures_roll_exec.py` + `rollover.py` + `cme_calendar.py` + multiplier `RiskGuard`), and Phase 4C wrapper/extra (`backend/pyproject.toml` optional `ibkr` extra pinning `nautilus_trader[ib]==1.231.0`, `nt_engine/adapters/ibkr.py`, client_id allocator, `(venue, account_code)` account isolation) implemented. Paper IB Gateway (`4002`) smoke test & `live_node.py` IBKR dispatch pending live Gateway credentials.
> **Prerequisite**: NautilusTrader `1.231.0` migration Phases 1, 1.5, 2, and 3 complete on `main` (`025101d`).
> **Phase 3.5 complete**: Legacy manual Binance REST (`brokers/binance_live.py`, `binance_signing.py`, `POST /api/live/orders`, `POST /api/live/reconcile`, `GET /api/live/clock-check`) deleted after the Binance USD-M DEMO smoke test passed cleanly with real numeric trade IDs, fees, realized PnL, Postgres mirroring, and WS relay.

---

## 1. Target asset classes & adapter reality

| Asset class | Backtest data source | Nautilus instrument | Live execution adapter (`1.231.0`) | Account model |
| :--- | :--- | :--- | :--- | :--- |
| **Crypto perps** *(done)* | Own Parquet lake + `funding.parquet` | `CryptoPerpetual` | `binance` (`USDT_FUTURES`) | `MARGIN` (`USDT`, prec 8) |
| **Stocks spot (long-term)** | Own lake (Alpaca / Yahoo / CSV) | `Equity` | `interactive_brokers` (IBKR) | `CASH` (`USD` / `INR`, prec 2) |
| **FX futures** (e.g. `6E`, `6J`) | Databento or IBKR historical | `FuturesContract` (`AssetClass.FX`) | `interactive_brokers` (IBKR) | `MARGIN` (`USD`, prec 2) |
| **Commodities futures** (e.g. `GC`, `CL`) | Databento or IBKR historical | `FuturesContract` (`AssetClass.COMMODITY`) | `interactive_brokers` (IBKR) | `MARGIN` (`USD`, prec 2) |
| **FX spot** *(optional data/ref)* | Own lake (Dukascopy / MT5 bridge) | `CurrencyPair` | None for MT5 (keep MT5 data-only) | `CASH` (multi-currency) |

**Verified adapter gaps in `nautilus_trader==1.231.0`**:
- **No Alpaca adapter**, **no MT5 adapter**, **no Coinbase adapter**.
- **IBKR requires an extra dependency**: importing `nautilus_trader.adapters.interactive_brokers.config` / `interactive_brokers_pyo3` requires the official `ibapi` package (`ModuleNotFoundError: No module named 'ibapi'` without it).

---

## 2. Instrument construction (`nt_engine/instruments.py`)

Verified constructors in `nautilus_trader==1.231.0`:
- **`Equity`**: `(instrument_id, raw_symbol, currency, price_precision, price_increment, lot_size=Quantity.from_int(1), ts_event, ts_init, ...)` — e.g. `AAPL.XNAS` (`USD`), `RELIANCE.NSE` (`INR`).
- **`FuturesContract`**: `(instrument_id, raw_symbol, asset_class, currency, price_precision, price_increment, multiplier, lot_size, underlying, activation_ns, expiration_ns, ts_event, ts_init, ...)` — e.g. `GCZ25.COMEX` (`AssetClass.COMMODITY`, `multiplier=100`, `underlying="GC"`).
- **Critical `Money` / currency precision rule**: `USDT` has precision `8`, whereas `USD`/`INR` have precision `2`. All sizing, fee quantization, and equity snapshots must read `Currency.from_str(code).precision` (never hardcode `1e-8` as in legacy `FillCore`).
- **Contract multiplier**: Futures notional = `price * qty * multiplier`. `RiskGuard.validate_pre_trade_risk`, `LiveRiskEngineConfig.max_notional_per_order`, and `QuantBaseStrategy._calc_affordable_qty` must multiply by `instrument.multiplier` when `multiplier != 1` (today they assume `multiplier == 1` for crypto).
- **Base currency per venue**: Extend `nt_engine/venues.py` so `alpaca_stocks`/`ibkr`/`cme`/`comex`/`nymex` use `USD`, `nse` uses `INR`, and crypto stays `USDT` (never assume `USDT`).

---

## 3. Futures expiry, rollover & continuous stitching

1. **Never trade a stitched series directly.** Continuous symbols (e.g. `GC.c.0`, `6E.c.0`) are **research/signal-only**. Live execution and backtest fills must resolve to a concrete dated `FuturesContract` (`GCZ25.COMEX`) with explicit `activation_ns` and `expiration_ns`.
2. **Backtest rollover policy** (new `nt_engine/rollover.py` in Phase 4):
   - Store per-contract raw Parquet partitions under `data/futures/{exchange}/{root}/{contract_code}/{tf}/YYYY-MM.parquet`.
   - Maintain a roll schedule table/JSON (`contract_code`, `first_notice_date`, `expiration_date`, `roll_date = min(volume_cross, expiration - N days)`).
   - Provide **two** modes:
     - *Signal series*: Panama back-adjusted (additive, preserves point spreads) or ratio-adjusted (multiplicative, preserves % returns) for indicators and Monte Carlo.
     - *Execution replay*: Explicit close-old / open-new market orders on `roll_date` at **unadjusted** contract prices, recording real commissions and slippage on both legs.
3. **Live rollover**: Never auto-roll silently on real money without explicit strategy opt-in (`roll_policy="alert_only"` default → blocks new entries within `N` days of `first_notice_date` and surfaces a UI alert; `"auto_close"` closes flat before expiry).

---

## 4. Sessions & exchange calendars

Reuse and extend existing `backend/src/quant_engine/data/calendars.py` (already contains `America/New_York`, `Asia/Kolkata`, NYSE holidays/early closes, NSE hours, Forex 17:00 ET rollover):
- Add **CME Globex** futures sessions (Sun 18:00 ET – Fri 17:00 ET, daily 17:00–18:00 ET maintenance break, CME holiday schedule for `GC`, `CL`, `6E`, `6J`).
- Enforce session awareness in:
  - Backtest gap checks / bar validation (do not flag overnight/weekend breaks as corrupt data).
  - Live node `on_bar` / order submission gates (reject orders outside allowed trading hours or within `X` minutes of session close if `flatten_eod=True`).
  - Research annualization (`252` equities, `260` FX/futures, `365` crypto — already in `calendars.py` / `mixed_alignment.py`).

---

## 5. Corporate actions & dividends (spot stocks)

Reuse existing `backend/src/quant_engine/data/corporate_actions.py` (`SplitAction`, `DividendAction`, `data/corporate_actions/{SYMBOL}.json`):
- **Backtest price basis**: Split-adjust historical bars on load (matching Yahoo/Alpaca `split_adjusted`), keeping raw unadjusted bars immutable on disk.
- **Cash dividends**: Add a `DividendModule(SimulationModule)` (same pattern as Phase 1.5 `FundingModule`, settling inside `pre_process(Bar)` via `self.exchange.adjust_account(Money(qty * dividend_per_share, quote_ccy))` on `ex_date` for held long shares).
- **Splits during open positions**: Document v1 policy — either pre-adjusted continuous bars with adjusted initial share qty, or reject unadjusted split crossings until a dedicated split event handler exists. Do **not** silently let a 10:1 split look like a −90% crash.

---

## 6. IB Gateway / TWS lifecycle, `ibapi` & credentials

1. **Process architecture**: IB Gateway (or TWS) is an **external local daemon** (Docker image or user-managed desktop app), NOT embedded in FastAPI or `live_node`.
   - Paper port: `4002` (Gateway) / `7497` (TWS). Live port: `4001` (Gateway) / `7496` (TWS).
   - Default to **paper port** (`4002`) with an explicit environment flag (`IBKR_MODE=paper|live`).
2. **Dependency gate**: Add `ibapi` (pinned version compatible with `nautilus_trader==1.231.0`'s `interactive_brokers` adapter) to an **optional dependency group** (`[project.optional-dependencies] ibkr = [...]`) in `backend/pyproject.toml` so crypto-only installs do not bloat or break. Verify `uv lock`, `mypy`, and `pytest` before writing `nt_engine/adapters/ibkr.py`.
3. **Credentials**: Reuse Fernet-encrypted `BrokerCredentialRow` (`brokers/credentials.py`) for `host`, `port`, `client_id`, `account_code` (IBKR authenticates via the Gateway session, not API key/secret strings). Never hardcode `account_code` or auto-restart Gateway with plaintext passwords in repo files.
4. **Client ID allocation**: Assign a unique integer `client_id` per `LiveStrategyRunRow` (e.g., allocated from Postgres) because IB Gateway rejects duplicate `client_id` connections.
5. **Currency & multi-account**: IBKR accounts may hold `USD`, `INR`, `EUR`, etc. Ensure `DEFAULT_LIVE_ACCOUNT_ID` is split per `(venue, account_code)` (never share one account row across Binance and IBKR).

---

## 7. Data source decision: Databento vs own Parquet lake

| Need | Recommendation | Cost / effort |
| :--- | :--- | :--- |
| **Stocks spot backtest** | Keep own lake (Alpaca IEX/SIP + Yahoo + CSV uploads) | Free / already built |
| **FX spot research** | Keep own lake (Dukascopy + MT5 bridge) | Free / already built |
| **CME/COMEX/NYMEX futures backtest** | **Start with Databento** (clean dated contracts, symbology, no stitching bugs) → write normalized Parquet into own lake (`data/futures/{exchange}/...`) | Paid per-GB; avoids building fragile scrapers |
| **Live bars & execution (stocks/FX/commodities futures)** | IBKR `interactive_brokers` adapter | Included with funded IBKR account + CME/COMEX market-data subscriptions |

Decision: **keep Project Quant's Parquet lake as the single backtest store** — Databento/IBKR historical pulls normalize into the lake once, so backtests remain offline, reproducible, and zero-network.

---

## 8. Non-goals & risks

- **No MT5 live Nautilus adapter** (custom `ExecClient` is multi-month effort; keep `mt5_bridge/` as-is).
- **No Alpaca live Nautilus adapter** (use IBKR for live stocks spot; keep Alpaca data-only).
- **Liquidation & margin parity**: IBKR portfolio/Reg-T margin differs from Binance crypto `LeveragedMarginModel`. Use `StandardMarginModel` or IBKR's real-time account margin updates in live mode.
- **FX exposure in multi-currency portfolios**: Track account base currency explicitly before summing PnL across `USD` and `INR`.

---

## 9. Concrete Phase 4 implementation slices (after sign-off)

1. **Phase 4A — Stocks Spot (`Equity` + dividends)** *(done)*:
   - Add `build_equity(...)` in `nt_engine/instruments.py`, multiplier/precision-safe sizing & `Money` quantum.
   - Add `DividendModule(SimulationModule)` reusing `corporate_actions.py`.
   - Backtest tests on local `AAPL` / `RELIANCE.NS` fixtures.
2. **Phase 4B — Futures Contracts & Rollover (`FuturesContract`)** *(done)*:
   - Added `build_futures_contract(...)` (with `margin_init`/`margin_maint`/`exchange` validation), `cme`/`comex`/`nymex` venue mapping (`nt_engine/venues.py`, `instruments.py:build_instrument_from_payload`), `runner.py` `StandardMarginModel` + whole-contract `MARGIN` wiring (plus `SignalReplayStrategy` `allow_short`/`None` signal support), `nt_engine/rollover.py` (schedule + case-insensitive live alerts + Panama/ratio signal stitching with `max_roll_gap` & UTC/positive-price guards), `nt_engine/futures_roll_exec.py` (unadjusted close-old/open-new execution-replay rollover), and CME Globex calendar rules in `data/cme_calendar.py`.
   - Multiplier-aware `RiskGuard` (`brokers/risk_guard.py`, rejecting `multiplier <= 0`, including `compute_live_position_notional`) + `nt_engine/live_guard.py` (`validate_live_order`, `validate_live_order_list`, `attach_live_guards`) + `nt_engine/live_node.py`.
3. **Phase 4C — IBKR Live Adapter** *(wrapper/extra done; paper Gateway `4002` smoke test pending)*:
   - Added optional `[project.optional-dependencies] ibkr = ["nautilus_trader[ib]==1.231.0"]` in `backend/pyproject.toml` (pins upstream `nautilus-ibapi==10.45.1`, `protobuf==5.29.6`, `defusedxml`).
   - Added `nt_engine/adapters/ibkr.py` (`resolve_ibkr_connection` paper `4002` default + dual `mode="live"` & `IBKR_MODE=live` opt-in + strict type/port/account validation, `allocate_ibkr_client_id` PG advisory-locked band-overlap allocator, `resolve_live_account_id` / savepoint `ensure_ibkr_account_row` per `(venue, account_code)`, lazy `build_ibkr_node_configs` requiring non-empty `load_ids`/`load_contracts`).
   - Remaining: wire `ibkr` branch into `live_node.py` / `routes_live_strategy.py` and run paper Gateway smoke test (connect → contract load → bar warmup → paper order → kill-switch → `kill -9` reconcile).
