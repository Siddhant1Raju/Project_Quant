# NautilusTrader Migration Plan — Project Quant

> **Audience**: a coding agent (Gemini Code) that will implement this plan with no other context.
> **Status**: implementation-ready, revision 5 (four adversarial review rounds + long-term alignment, §14). Every path, symbol,
> column, and Nautilus API name below was verified against the live repo
> (`/home/pavan/AntiGravity stuff/Project_Quant`) and the installed `nautilus_trader==1.231.0`
> (introspected + executed in a scratch venv), **not** the website "latest" docs, which describe
> the upcoming 2.0 RC and will mislead you.

Repos and commands are run from the repo root:
`/home/pavan/AntiGravity stuff/Project_Quant`

---

## 0. Version decision (read first)

**Pin `nautilus_trader==1.231.0`. This is a hard constraint, not a preference.**

Verified on this machine: `nautilus_trader==2.0.0rc12` declares
`requires-python = ">=3.13,<3.16"`. The repo pins `requires-python = ">=3.12,<3.13"` in
`backend/pyproject.toml` and runs on CPython 3.12.16. `uv pip install 'nautilus_trader==2.0.0rc12'`
fails resolution with *"Python version (3.12.16) does not satisfy Python>=3.13,<3.16"*. Adopting the
RC would force a Python 3.13 upgrade across the whole backend (numba/scipy/polars/pyarrow wheels,
mypy/ruff toolchain, CI) — an out-of-scope migration on top of an engine migration.

Therefore: **1.231.0 only.** The consequences are real and are designed around explicitly below:

1. **Perpetual funding is NOT settled by the 1.231.0 backtest engine.** Verified:
   `nautilus_trader.backtest.modules` contains only `FXRolloverInterestModule` (plus the abstract
   `SimulationModule` / `SimulationModuleConfig` bases). Feeding `FundingRateUpdate` delivers the
   data to strategies (`on_funding_rate`) but does **not** debit/credit account cash. **Phase 1
   (parity window) ships WITHOUT funding simulation.** A `FundingModule` is a gated **Phase 1.5**
   follow-up (§4.4): a `SimulationModule` that overrides **only `process(ts_now)`** (verified: the
   `BacktestEngine` never calls `pre_process` / `on_funding_rate` on registered modules — only
   `process(ts_now)`, 4× per bar) and accrues funding from a preloaded funding map, gated on the
   Phase 0 probe confirming account cash can be debited/credited inside `process()`. If the probe
   fails, fall back to offline funding accrual or accept the documented gap. Stated plainly in §4.4.
2. **Liquidation is NOT available on the low-level `BacktestEngine`.** Verified:
   `BacktestEngine.add_venue(...)` has **no** `liquidation_enabled` parameter (its signature ends at
   `price_protection_points`, `settlement_prices`); `LeveragedMarginModel` locks margin but never
   force-closes. Liquidation **is** configurable on the high-level
   `BacktestVenueConfig(liquidation_enabled=True, liquidation_trigger_ratio=..., liquidation_cancel_open_orders=...)`
   used by `BacktestNode`. See §6 for the runner decision (low-level engine now, BacktestNode later
   if liquidation parity is required).

Key 1.231.0 facts you must not rediscover by trial and error (all verified by executing probes):

- **Config objects are `msgspec.Struct`, not pydantic.** No `.model_dump()`, no `.model_fields`;
  use keyword args + `.dict()`.
- Fee / fill / margin **model classes** live in `nautilus_trader.backtest.models`; their **config
  classes** live in `nautilus_trader.config`. `MakerTakerFeeModel()` takes **no kwargs** (fees come
  from `instrument.maker_fee` / `instrument.taker_fee`); its config `MakerTakerFeeModelConfig` is
  empty. For `BacktestVenueConfig.fee_model` you must pass an
  `ImportableFeeModelConfig(fee_model_path=..., config_path=..., config={})` or leave it `None`.
- `OrderFactory` is in `nautilus_trader.common.factories`; `Strategy` exposes it as
  `self.order_factory`. `Strategy` has **no** `self.venue` attribute — capture the `Venue` yourself.
- `OrderFilled` is in `nautilus_trader.model.events` (fields `last_px`, `last_qty`, `commission`,
  `order_side`, `trade_id`, `position_id`, `account_id`, `ts_event`, `liquidity_side`, …).
  `PositionOpened` has `signed_qty`, `quantity`, `side`, `avg_px_open`, `entry` (there is **no**
  `net_qty`).
- `Portfolio.equity(venue=None, account_id=None)` returns `dict[Currency, Money]`; call it with an
  explicit `venue=` and index by currency, then `.as_decimal()` (verified `Money.as_decimal()`).
- `Currency("USDT")` is a `TypeError` — use `Currency.from_str("USDT")`.
- `Bar` price **and** volume precisions must equal the instrument's `price_precision` and
  `size_precision` respectively (verified `RuntimeError: invalid bar.volume.precision=1 did not
  match instrument.size_precision=4`).
- `BacktestEngine.add_instrument(...)` **before** `add_venue(...)` raises `InvalidConfiguration`.
- The live node is `nautilus_trader.live.node.TradingNode`; it has **only**
  `add_data_client_factory(name, factory_type)` / `add_exec_client_factory(name, factory_type)`
  (no `add_strategy`, no `add_instrument_provider`). Strategies go through
  `node.trader.add_strategy(strategy)`. Client configs are passed via the `data_clients` /
  `exec_clients` dicts keyed by the **same** `name` string you register the factory under.
- Binance USD-M account type enum is `BinanceAccountType.USDT_FUTURES`; coin-M `COIN_FUTURES`.
  Testnet/DEMO selection and their URL mismatch is covered in §7.1.
- Cache backend is Redis via `CacheConfig(database=DatabaseConfig(type="redis", host=..., port=6379))`
  (Redis ≥ 6.2); `database=None` = in-memory (state lost on restart; Nautilus reconciliation
  recovers from the venue).

---

## 1. Decision summary & scope table

Replace the hand-rolled backtest/execution core with NautilusTrader as the backtest + live
execution engine, behind a single seam: the worker `job_runner` payload gains an `engine` field;
`engine="nautilus"` runs Nautilus and returns a `BacktestResult`-shaped DTO that feeds the
**same** `save_backtest_artifacts` writer (Phase 1 adds the `is_close` key, §3.2/§3.3). Artifact JSON
schema otherwise, `metrics.py` field names, and
the UI + Monte Carlo consumers stay byte-compatible. One `nt_engine/` package owns all Nautilus
code. Legacy engine runs in parallel behind a flag until parity is proven, then the legacy
**backtest** code is deleted.

**Critical scoping correction (from review):** the `quant_engine/execution/` package (FillCore +
types + filters) is the **PaperBroker's** fill engine — it is NOT the backtest engine being
replaced. It is out of scope and **stays alive**. Only the backtest-specific files and the
`quant_sdk` strategy/context shim (including `strategies/sma_crossover.py`, after the seed path is
repointed to `nt_engine/strategies/sma_crossover.py`) are deleted.

### Scope table (exact paths)

| Fate | Path | Notes |
| :--- | :--- | :--- |
| **KEEP (1-line edit to types.py)** | `backend/src/quant_engine/execution/*` (`fill_core.py`, `filters.py`, `types.py`, `__init__.py`) | PaperBroker's fill engine — out of scope. Do NOT delete. Phase 1 adds `is_close: bool = False` to `FillRecord` (§3.3). |
| **KEEP (repair imports)** | `backend/src/quant_engine/metrics.py` | Keeps `from quant_engine.execution.types import FillRecord` (canonical, §3.3) + fix SELL-only rule to `is_close` (§3.3). |
| **KEEP (repair imports + edit)** | `backend/src/quant_engine/backtest/artifacts.py` | Type `result` as `BacktestResultLike` Protocol (§3.3, no concrete-class repoint). **Add `"is_close": f.is_close` to `trades_payload`** (14→15 keys, §3.2/§3.3). `SDK_VERSION` stays here and is re-exported. |
| **KEEP (unchanged)** | `backend/src/quant_engine/research/*` | Monte Carlo + Efficient Frontier read `trades.json`/`equity_curve.json`/Parquet lake. |
| **KEEP (unchanged)** | `backend/src/quant_engine/data/*` | Parquet lake, reader, contracts, futures_data, calendars, corporate actions. |
| **KEEP (edit ORM models + migration)** | `backend/src/quant_engine/db/*` | Phase 1 edits `models.py` (`BacktestRunRow.engine`, `LiveStrategyRunRow`) and `models_trading.py` (`FillRow.exchange_trade_id` + partial unique indexes) so `Base.metadata.create_all` in `tests/conftest.py` matches migration 0004 (§3.4). Plus the new Alembic migration `0004_nt_engine.py`. |
| **KEEP (small edits)** | `backend/src/quant_engine/cli.py` | Its `quant backtest` command imports deleted backtest names — repoint to `nt_engine` in Phase 2 (§9.2). |
| **KEEP (small edits)** | `backend/src/api/*`, `backend/src/worker/*` | Additive: `engine` flag, live start/stop endpoints (§3.5), loopback relay hardening (§3.6). |
| **KEEP (small edits, Phase 1)** | `backend/src/worker/research_runner.py` | Monte Carlo/Efficient Frontier logic untouched; **its SELL-only filter (~lines 39-43) is replaced with the `is_close` rule (Phase 1, §3.3/§9.1)**. |
| **KEEP (small edits, Phase 2)** | `backend/src/quant_engine/db/importer.py` | `seed_builtin_scripts` imports `quant_sdk.strategies.sma_crossover` — repoint to `nt_engine/strategies/sma_crossover.py` in Phase 2 before deleting the SDK copy. |
| **KEEP (small edits)** | `backend/src/brokers/{credentials,risk_guard,adapter,mt5_adapter,paper,paper_*}.py` | `risk_guard.py` edited in Phase 3 (§7.3); the rest unchanged. |
| **KEEP until Phase 3.5 cleanup** | `backend/src/brokers/binance_live.py`, `backend/src/brokers/binance_signing.py` | Manual REST live path stays through Phase 3; deleted in Phase 3.5 once the Nautilus node is proven (§7.8, §9 Phase 3.5). |
| **KEEP (unchanged)** | `mt5_bridge/`, all `src/` frontend except the listed UI edits | Manual PaperBroker/OrderPanel out of scope. |
| **DELETE (Phase 2)** | `backend/src/quant_engine/backtest/engine.py`, `futures_engine.py`, `causality.py` (+ their `__init__.py` re-exports) | Replaced by `nt_engine/runner.py`. `universe.py` and `artifacts.py` stay. **Extract `verify_vectorized_prefix_canary` first** (it lives in `causality.py:139` and `causality.py` imports the deleted `engine`/`quant_sdk` modules): move it, dependency-free, to new `quant_sdk/canary.py` (or `safety.py`), repoint `worker/job_runner.py` + `backtest/__init__.py`, THEN delete `causality.py`. |
| **DELETE (Phase 2)** | `backend/src/quant_sdk/strategy.py`, `context.py`, `strategies/sma_crossover.py` | Replaced by Nautilus `Strategy`. `strategy.py`/`context.py` are imported by `quant_sdk/strategies/sma_crossover.py` (`BarContext`, `OrderIntent`, `Strategy`), so all three go together **after** `quant_engine/db/importer.py` is repointed to `nt_engine/strategies/sma_crossover.py` and the legacy `job_runner` branch (which imports `SmaCrossoverStrategy`/`generate_signals`) is removed. `quant_sdk/safety.py` stays (gates custom scripts). |
| **DELETE (Phase 2)** | `backend/tests/test_causality_and_oracle.py` + backtest-engine assertions in `test_fill_core_golden.py` | FillCore is PaperBroker's engine and its pure tests stay; causality tests go. |
| **NEW** | `backend/src/nt_engine/` | See §9.1 for the module split (each <300 lines). |

### Dependency change

Add `nautilus_trader==1.231.0` to `backend/pyproject.toml` `[project].dependencies` and run
`uv lock` / `uv sync`. This is the **only** new dependency (explicitly asked). Do **not** add
Redis/IBKR gateway SDKs in Phase 1–3.

**Resolution gate (Phase 1 step 0, must pass before coding):** Nautilus pulls `pandas`, `numpy`,
`pyarrow`, `uvloop` and may bump `numpy`/`pandas` past what `numba`/`scipy`/`polars`/`duckdb`
require. Run:

```bash
uv lock --project backend && uv sync --project backend
uv run --project backend pytest backend/tests/test_phase5_research_and_sandbox.py  # numba/scipy/duckdb still work
```

If `numba`/`scipy` conflict with the `numpy` Nautilus forces, pin an explicit `numpy` upper bound
that satisfies both and re-verify. This is a known risk, not a blocker — but it must be checked
before writing any `nt_engine` code.

---

## 2. Target architecture & process map

```
┌────────────────────────── Project Quant (unchanged) ──────────────────────────┐
│  React UI  ── REST/WS ──► FastAPI (127.0.0.1:8000)                            │
│    ├ /api/backtests  ──► routes_backtests.py  ──► backtest_runs (Postgres)    │
│    ├ /api/live/*     ──► routes_live.py (creds, risk-guard, kill-all,         │
│    │                     live strategy start/stop)                            │
│    └ /ws/market      ──► MarketWsHub (orders/positions/account events)        │
│                                                                               │
│  Fenced worker supervisor (worker/supervisor.py)                              │
│    └ claim (FOR UPDATE SKIP LOCKED + lease_token) ─► subprocess job_runner    │
│         payload.engine == "nautilus"                                          │
│              │                                                                │
│              ▼                                                                │
│         nt_engine.runner.run_nautilus_backtest(payload)                       │
│              │  load_candles (Parquet lake) ─► Nautilus Bars                  │
│              │  build CryptoPerpetual/Equity/... instruments                  │
│              │  BacktestEngine + Strategy (built-in | signal-replay wrapper)  │
│              │  capture fills via on_order_filled ─► BacktestResult DTO       │
│              ▼                                                                │
│         save_backtest_artifacts(...)   (same schema + is_close)                │
│         data/backtests/{run_id}/{strategy.py,metrics.json,equity_curve.json,  │
│                                 drawdown_curve.json,trades.json,manifest.json}│
└───────────────────────────────────────────────────────────────────────────────┘

Live (separate long-lived process, NOT inside FastAPI):
  nt_engine/live_node.py  (python -m nt_engine.live_node)
    ├ TradingNode(TradingNodeConfig(data_clients/exec_clients keyed "BINANCE", cache))
    ├ add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)
    ├ add_exec_client_factory("BINANCE", BinanceLiveExecClientFactory)
    ├ node.build(); node.trader.add_strategy(SmaCrossoverStrategy(...))
    ├ warmup: strategy.on_start → request_bars(...)
    ├ RiskGuard pre-submit hook (reads Postgres risk_guard_configs each signal)
    ├ persists fills/orders/positions/equity → Postgres (dedicated live account_id)
    │   + broadcasts on MarketWsHub via loopback relay
    └ kill switch: Postgres flag polled per bar → cancel_all + halt submit
```

Notes:

- The Nautilus backtest runs **inside** the existing fenced `job_runner` subprocess (RLIMIT_CPU /
  output cap / lease fencing unchanged). Nautilus is a library call — no separate daemon.
- The live node is a **separate process** holding persistent websockets + clock; FastAPI stays
  stateless and 127.0.0.1-bound.
- Postgres remains the source of truth for app-visible state; Nautilus's cache is only its
  internal state, mirrored to Postgres for the UI.

---

## 3. Interface contracts

### 3.1 Run payload additions

Add `engine` end-to-end. It must flow through **three** files (verified):

1. `worker/queue.py` — `ClaimedJob` currently has **13 fields and no `engine`**. Add
   `engine: str` to the dataclass and set it in `claim_next_job` (read `BacktestRunRow.engine`).
2. `worker/supervisor.py` — `_build_job_payload` emits `"engine": job.engine` for backtest jobs.
3. `worker/job_runner.py` — dispatch on `payload.get("engine")`.

```jsonc
{
  "run_id": "...", "job_type": "backtest",
  "engine": "nautilus",            // NEW: "nautilus" | "legacy"
  "data_dir": "...", "script_id": "sma_crossover", "source_code": "...",
  "is_builtin": true,               // NEW: skip AST validation for builtin/registry strategies (§5.4)
  "mode": "on_bar",
  "venue": "binance_futures", "venue_symbol": "BTCUSDT", "interval": "1h",
  "start_ts": "...", "end_ts": "...", "params": {...},
  "tick_size": "0.01", "step_size": "0.001", "min_notional": "10.00",
  "taker_fee_bps": "4", "slippage_bps": "1", "initial_cash": "10000",
  "enforce_universe": true
}
```

`job_runner._run_payload` dispatches:

```python
if payload.get("engine") == "nautilus":
    result = run_nautilus_backtest(payload)   # nt_engine.runner
else:
    result = <existing legacy dispatch>       # legacy branch keeps its own guards, incl.
                                              # the binance_futures sma_crossover-only check
save_backtest_artifacts(...)  # same writer both paths; Phase 1 adds "is_close" to trades.json (§3.2/§3.3)
```

**Move the futures guard into the legacy branch.** `job_runner.py:83-85` currently does
`if venue == "binance_futures": if script_id != "sma_crossover": raise ...` unconditionally. The
Nautilus branch must not inherit it (Nautilus supports any vetted strategy on futures). Keep the
guard only in the legacy path.

`submit_backtest` (`routes_backtests.py`) adds `engine: str = "nautilus"` to
`CreateBacktestRequest` (or `"legacy"` during the parity window, §9.2), validates against
`{"nautilus","legacy"}`, and stores it on `BacktestRunRow.engine`. The frontend `backtestClient.ts`
needs **no** change (it never sends `engine`).

### 3.2 DTO: Nautilus → artifact JSON mapping

The runner produces a `BacktestResult`-shaped object consumed unchanged by `save_backtest_artifacts`
(§3.3). **Capture fills from `OrderFilled` events in the strategy's `on_order_filled` hook — do NOT
use `generate_order_fills_report()`** (verified: that report is per-order, with columns
`type/side/quantity/filled_qty/avg_px/slippage/commissions/status/...` — it has **no** `last_px`,
`last_qty`, `realized_pnl`, `position_qty_after`, `avg_entry_after`, or `cash_after`).

| Artifact field | Source in Nautilus 1.231.0 | Notes |
| :--- | :--- | :--- |
| `fill_id` | enumerate captured fills in event order (1-based) | Same as legacy `len(fills)+1`. |
| `venue_symbol` | `event.instrument_id.symbol.value`, strip `-PERP` | `"BTCUSDT"` (see §4.3). |
| `side` | `event.order_side` → `"BUY"`/`"SELL"` | |
| `source` | map from `event.order_type` + context: entry `MARKET`→`"bar_open"`; `LIMIT` TP→`"tp_hit"`; `STOP_MARKET` SL→`"sl_hit"`; liquidation→`"liquidation"` (only if BacktestNode liquidation is used, §4.5). |
| `time` | `event.ts_event` (ns) → ISO-8601 UTC `datetime` | ms precision preserved. |
| `raw_price` | `event.last_px` | Nautilus has no pre-slippage price; set `raw_price == fill_price` (§4.6). |
| `fill_price` | `event.last_px` (already includes fill-model slippage) | |
| `qty` | `event.last_qty` | |
| `notional` | `last_px * last_qty` | |
| `fee` | `event.commission.as_decimal()` | In account/quote currency. |
| `realized_pnl` | Δ of `position.realized_pnl` around the fill (track prior per instrument) | `0` on entry; on close = closing realized PnL. |
| `position_qty_after` | `position.quantity` (unsigned) after the fill, from `cache.position(position_id)` | |
| `avg_entry_after` | `position.avg_px_open` after the fill, or `None` when flat | |
| `cash_after` | account balance (quote currency) after the fill, from `cache.account(account_id).balances_total()` | |
| `is_close` *(new)* | `event.order_side` is the opposite of the position's side, or `position.quantity == 0` after the fill | **New field**, see below. |

**Add an explicit `is_close` boolean field to `trades.json`.** The current
`metrics.py` and `research_runner.py` treat `side == "SELL"` as a closing trade — correct for
spot-long-only but wrong for perp shorts (a short close is a BUY) and FX/commodity futures. Rule:
`is_close = (event.order_side == BUY and prior position was short) or (event.order_side == SELL and
prior position was long)`. `metrics.py` + `research_runner.py` + the parity harness all switch from
"`side == SELL`" to "`is_close is True`" (fallback `realized_pnl != 0` for old artifacts without the
field). **`artifacts.py` currently writes 14 hardcoded keys and no `is_close`** — Phase 1 must edit
`artifacts.py`'s `trades_payload` list comprehension to add `"is_close": f.is_close` (making it 15
keys; see §3.3). Adding a field is safe: the frontend `BacktestTradeDto` only types 11 keys and old
consumers ignore extra fields.

Equity curve (`equity_curve.json` + `drawdown_curve.json`), recorded at each bar **close**:

- `ts` = `bar.ts_event` (ns → ISO). This is the bar-**open** timestamp — matches the lake's
  open-timestamped `ts`.
- `equity` = `self.portfolio.equity(venue=self._venue)[Currency.from_str("USDT")].as_decimal()`
  (capture `self._venue` in the strategy constructor; `Strategy` has no `self.venue`).
- `cash` = account balance in quote currency (`cache.account(account_id).balances_total()[...]`).
- `drawdown_pct` = recomputed by `metrics.compute_drawdown_series` (kept verbatim).

Record these inside the strategy's `on_bar` (recording hook on the built-in base, or the
signal-replay wrapper). This reproduces the legacy "mark equity at bar close" semantics.

`metrics.json` — keep `metrics.py` field names: `initial_cash, final_equity, total_return_pct,
net_pnl, total_fees, max_drawdown_pct, sharpe_ratio (√365 daily UTC), total_fills, closed_trades,
win_rate_pct, profit_factor`. **Do not use Nautilus `PortfolioAnalyzer` for the artifact** — the UI
and Monte Carlo parse exactly these keys.

`manifest.json` — `save_backtest_artifacts` writes it; extend `metadata` with
`"engine": "nautilus"`, `"nt_version": nautilus_trader.__version__`. Keep `engine_version` /
`sdk_version` / `cleaner_version` as-is for backward compat.

### 3.3 One canonical `FillRecord` + `metrics.py` / `artifacts.py` / `research_runner.py`

**Do NOT duplicate `FillRecord`.** During the Phase 1 parity window legacy callers still construct
and consume `FillRecord`, so there is exactly **one** canonical `FillRecord`:

- **`quant_engine/execution/types.py::FillRecord` stays the canonical class.** Phase 1 adds one
  field: `is_close: bool = False` (15th field; keyword-defaulted so existing positional/keyword
  callers keep working). `nt_engine/runner.py` constructs **this same class**
  (`from quant_engine.execution.types import FillRecord`). `metrics.py` and `artifacts.py` keep
  importing `FillRecord` from `quant_engine.execution.types` — **no import repoint, no
  `nt_engine.result.FillRecord`.**
- **`EquityPoint` and `BacktestMetrics` stay where they are in `quant_engine/metrics.py`.** Do not
  move or redefine them.
- **`nt_engine/result.py` holds ONLY the `BacktestResult` DTO** (minimal dataclass; no
  `execution_events` needed since `save_backtest_artifacts` reads exactly four attributes):
  ```python
  @dataclass
  class BacktestResult:
      run_id: str
      state: Any                      # holder exposing .fills: tuple[FillRecord, ...]
      metrics: BacktestMetrics        # from quant_engine.metrics
      equity_curve: list[EquityPoint] # from quant_engine.metrics
  ```
  `nt_engine/runner.py` builds this `BacktestResult` with canonical `FillRecord`s.

  **Do NOT repoint `artifacts.py` to one concrete `BacktestResult` class in Phase 1.**
  `engine.py` / `futures_engine.py` are still alive during the parity window and return
  `quant_engine.backtest.engine.BacktestResult`, while `nt_engine` returns
  `nt_engine.result.BacktestResult` — two different dataclasses, both passed into
  `save_backtest_artifacts` (`worker/job_runner.py:139`) → `mypy --strict` failure. Fix:
  `nt_engine/result.py` also defines a structural Protocol and `save_backtest_artifacts` is typed
  against it, so both classes satisfy it:
  ```python
  class BacktestResultLike(Protocol):
      run_id: str
      state: Any
      metrics: BacktestMetrics
      equity_curve: Sequence[EquityPoint]   # legacy: tuple[...], Nautilus: list[...]
  ```
  Phase 1 changes `artifacts.py`'s `result` annotation to `BacktestResultLike` (drop the concrete
  `BacktestResult` import). Phase 2 deletes the legacy class, leaving only
  `nt_engine.result.BacktestResult`.
- **`quant_engine/metrics.py`** — Phase 1 edit: replace `sell_fills = [f for f in fills if
  f.side == "SELL"]` with `closing = [f for f in fills if f.is_close or f.realized_pnl != 0]`.
  Keep `from quant_engine.execution.types import FillRecord` as-is. **Do NOT leave `metrics.py`
  untouched.**
- **`quant_engine/backtest/artifacts.py`** — Phase 1 edits: (a) type the `result` parameter as
  `BacktestResultLike` Protocol (drop the concrete `BacktestResult` import — do NOT repoint to
  `nt_engine.result.BacktestResult`, above); (b) add `"is_close": f.is_close,` to the
  `trades_payload` dict (lines ~77-95, currently 14 keys → 15). Nothing else changes.
- **`worker/research_runner.py`** — Phase 1 edit (~lines 39-43): replace
  `if str(t.get("side", "")).upper() == "SELL"` with
  `if t.get("is_close") or ("is_close" not in t and float(t["realized_pnl"]) != 0)` (use
  `is_close` when present, fall back to `realized_pnl != 0` for pre-existing artifacts).

`save_backtest_artifacts` only reads `result.state.fills`, `result.metrics` (via `asdict`),
`result.equity_curve`, and `result.run_id`, so the minimal `BacktestResult` above is sufficient.
Grep the plan/appendix: there is **no** `nt_engine.result.FillRecord` / `EquityPoint` /
`BacktestMetrics` definition anywhere in this design.

### 3.4 DB changes — Alembic migration `0004_nt_engine.py`

Verify table/column names in `backend/src/quant_engine/db/models.py` before writing (the names
below are exact). Add `down_revision = "0003_phase6_futures_risk_live"` and use plain Alembic DDL
(no `onupdate=` — that is ORM-only).

```python
# 0004_nt_engine.py
down_revision = "0003_phase6_futures_risk_live"

def upgrade():
    op.add_column("backtest_runs", sa.Column("engine", sa.String(16), nullable=False,
                  server_default="legacy"))

    # Crash-recovery idempotency (§7.6): deterministic order/fill keys.
    op.execute("CREATE UNIQUE INDEX uq_orders_account_client_order ON orders (account_id, client_order_id) WHERE client_order_id IS NOT NULL")
    op.add_column("fills", sa.Column("exchange_trade_id", sa.String(64), nullable=True))
    op.execute("CREATE UNIQUE INDEX uq_fills_exchange_trade ON fills (exchange_trade_id) WHERE exchange_trade_id IS NOT NULL")

    op.create_table(
        "live_strategy_runs",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("account_id", sa.String(64), sa.ForeignKey("accounts.id"), index=True),
        sa.Column("script_id", sa.String(64), sa.ForeignKey("python_scripts.id"), index=True),
        sa.Column("strategy_class", sa.String(128), nullable=False),   # "nt_engine.strategies.SmaCrossoverStrategy"
        sa.Column("venue", sa.String(32), nullable=False),             # "binance_futures"
        sa.Column("venue_symbol", sa.String(32), nullable=False),      # "BTCUSDT"
        sa.Column("params_json", sa.JSON, nullable=False, server_default="{}"),
        sa.Column("status", sa.String(16), index=True, server_default="starting"),
        sa.Column("node_instance_id", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text, nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )

def downgrade():
    op.drop_table("live_strategy_runs")
    op.drop_index("uq_fills_exchange_trade", table_name="fills")
    op.drop_column("fills", "exchange_trade_id")
    op.drop_index("uq_orders_account_client_order", table_name="orders")
    op.drop_column("backtest_runs", "engine")
```

**Live fills/positions/orders reuse the existing tables** (§7.5) with a dedicated live
`AccountRow`. `orders.client_order_id` gains a partial unique index and `fills.exchange_trade_id`
a unique column so reconciliation/idempotent re-sync on crash-restart is safe (§7.6).

**ORM models must move with the migration (Phase 1, same commit).** Backend tests build the schema
with `Base.metadata.create_all` (`backend/tests/conftest.py:55-56`), NOT Alembic, so `0004` alone
does nothing for tests. Phase 1 also edits:
- `backend/src/quant_engine/db/models.py` — add `BacktestRunRow.engine` (String(16), server_default
  `"legacy"`), add `LiveStrategyRunRow` matching the table above, export it from `__all__`.
- `backend/src/quant_engine/db/models_trading.py` — add `FillRow.exchange_trade_id` +
  `Index("uq_fills_exchange_trade", "exchange_trade_id", unique=True, postgresql_where=text("exchange_trade_id IS NOT NULL"))`
  and the partial unique `Index` for `orders(account_id, client_order_id)` (mirror the SQL in `0004`).
  **Pass BOTH `postgresql_where=` and `sqlite_where=` with the same predicate** — `test_phase2_data_sources.py`
  and `test_csv_import_and_inventory.py` call `Base.metadata.create_all` on SQLite too (§Phase 2 gate).

### 3.5 New / changed API endpoints

- `POST /api/backtests` — add `engine` field (§3.1). **Changed, additive.**
- `GET /api/backtests/{run_id}` — `_run_to_dict` adds `"engine": row.engine`. **Additive.**
- `POST /api/live/strategy` — start: `{account_id?, script_id, strategy_class?, params, venue,
  venue_symbol}` → creates `live_strategy_runs` row and signals the live node (§7.7). **New.**
- `POST /api/live/strategy/{run_id}/stop` — set `status=stopping`; node halts + flattens. **New.**
- `GET /api/live/strategy` / `GET /api/live/strategy/{run_id}` — status + last error. **New.**
- `GET /api/live/account` (and `/api/live/{orders,positions,fills}`) — serve the live account's
  rows using **direction-aware mappers from `nt_engine/persistence.py`** (§7.5), **not** the
  spot-only `paper_queries.py` helpers (which hardcode `side="LONG"`, `margin=0`, long-only PnL).
- `/api/live/kill-all`, `/api/live/risk-config`, `/api/live/credentials`, `/api/live/clock-check`,
  `/api/live/orders`, `/api/live/reconcile` — **unchanged in Phase 3**; the node consumes the same
  Postgres state and `/api/live/kill-all` engages the same kill-switch flag it polls.
  **Phase 3.5 then rewires/removes them** (§9 Phase 3.5): `kill-all` gets a new response contract
  (flip DB flag + signal node, no REST cancel), `clock-check` is removed, manual `POST
  /api/live/orders` + `POST /api/live/reconcile` are deleted, and `GET /api/live/orders` inlines
  `to_reconciliation_dict` or retires. `risk-config` + `credentials` + `kill-all` stay.

### 3.6 WS events + loopback relay hardening

The live node broadcasts the **same** channel/event shapes the UI consumes (verified in
`brokers/paper_state.py` and `market_hub.py`):

- `{"channel":"positions","eventType":"PositionOpened|PositionUpdated|PositionClosed", accountId, positionId, ...}`
- `{"channel":"orders","eventType":"OrderFilled", ...}`
- `{"channel":"account","eventType":"EquityUpdated", ...}`

The node is a separate process and cannot call the in-process `MarketWsHub`. Add a **loopback-only
relay** `POST /api/live/ws-relay` that the node calls to `hub.publish_channel_event(...)`.

**The existing `/mcp` loopback check only inspects `Host`/`Origin` headers** (verified in
`routes_mcp.py:_is_loopback`) — that is spoofable by any local process. The relay must be stricter:

```python
def _is_trusted(request):
    host_ok = request.client.host in {"127.0.0.1", "::1"}          # socket peer, not headers
    token = request.headers.get("x-ws-relay-token", "")
    return host_ok and secrets.compare_digest(token, RELAY_TOKEN)  # per-process random token
```

`RELAY_TOKEN` is a random per-boot secret shared between FastAPI and the live node (env var
`QUANT_WS_RELAY_TOKEN`, or a 0600 file under the config dir). Use `secrets.compare_digest`, not
`==`. Alternative: a Unix socket, but the token approach reuses the existing HTTP path.

---

## 4. Data mapping (lake → Nautilus)

### 4.1 Lake DataFrame → Nautilus `Bar`

`load_candles(...)` returns `ts/open/high/low/close/volume/quote_volume/trade_count`, where `ts`
is `pl.Datetime("ms","UTC")` (bar-**open**). **Do not `int(row["ts"])`** (raises on a datetime).
Convert with `.dt.epoch("ns")`, and build Price/Quantity at the **instrument's** precisions.

```python
# nt_engine/bars.py
from nautilus_trader.model.data import Bar, BarType, BarSpecification
from nautilus_trader.model.enums import BarAggregation, PriceType, AggregationSource
from nautilus_trader.model.objects import Price, Quantity

def df_to_nautilus_bars(df, instrument_id, step, aggregation, price_prec, size_prec) -> list[Bar]:
    spec = BarSpecification(step, aggregation, PriceType.LAST)
    bar_type = BarType(instrument_id, spec, AggregationSource.EXTERNAL)  # EXTERNAL is default
    interval_ns = timeframe_ns(step, aggregation)
    ts_ns = df.get_column("ts").dt.epoch("ns")      # ms Datetime -> int ns, bar OPEN
    bars = []
    for i, row in enumerate(df.iter_rows(named=True)):
        ts_event = int(ts_ns[i]); ts_init = ts_event + interval_ns   # bar CLOSE
        bars.append(Bar(
            bar_type,
            Price(row["open"], price_prec), Price(row["high"], price_prec),
            Price(row["low"], price_prec),  Price(row["close"], price_prec),
            Quantity(row["volume"], size_prec),
            ts_event, ts_init,
        ))
    return bars
```

- `ts_event` = bar **open** (ms→ns); `ts_init` = bar **close** (open + interval). Matches the
  legacy open-timestamped `ts` and Nautilus's `ts_init == close` requirement.
- **Precisions must match the instrument exactly** (verified `RuntimeError` on mismatch): bar OHLC
  `Price(value, price_precision)`; bar `volume` `Quantity(value, size_precision)`. OHLC values are
  implicitly rounded to the tick precision by the `Price` constructor — correct (legacy also
  quantizes fills to tick size).
- Timeframes → `BarSpecification(step, aggregation, PriceType.LAST)`:
  `1m→(1,MINUTE)`, `5m→(5,MINUTE)`, `15m→(15,MINUTE)`, `30m→(30,MINUTE)`, `1h→(1,HOUR)`,
  `4h→(4,HOUR)`, `1d→(1,DAY)`, `1w→(1,WEEK)`. All valid steps in 1.231.0.
- `quote_volume` / `trade_count` have no `Bar` slot — drop them.
- Feed via `engine.add_data(bars)` (accepts a `list[Bar]`, `sort=True` default).

### 4.2 Instrument construction from DB `Instrument` row + futures brackets

`CryptoPerpetual` constructor (verified): `(instrument_id, raw_symbol, base_currency,
quote_currency, settlement_currency, is_inverse, price_precision, size_precision, price_increment,
size_increment, ts_event, ts_init, multiplier, lot_size, max_quantity, min_quantity, max_notional,
min_notional, max_price, min_price, margin_init, margin_maint, maker_fee, taker_fee,
tick_scheme_name, info)`.

**Postgres `tick_size`/`step_size` are `Numeric(20,10)`, so `str(Decimal("0.0100000000"))` carries
10 trailing digits — strip them before deriving precision.** Use `Price.from_str` /
`Quantity.from_str` with a normalized string, then read `.precision` from the resulting object.

```python
# nt_engine/instruments.py
from nautilus_trader.model.instruments import CryptoPerpetual, Equity, CurrencyPair
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue
from nautilus_trader.model.objects import Money, Price, Quantity, Currency
from decimal import Decimal

def _strip(s: str) -> str:
    return format(Decimal(s).normalize(), "f")   # "0.0100000000" -> "0.01"

def build_crypto_perpetual(inst, *, margin_maint: Decimal, ts_ns: int) -> CryptoPerpetual:
    venue_name = venue_to_nt(inst.venue)          # §4.3
    instrument_id = InstrumentId.from_str(
        f"{inst.venue_symbol}-PERP.{venue_name}" if inst.venue == "binance_futures"
        else f"{inst.venue_symbol}.{venue_name}"
    )
    taker_fee = Decimal(inst.taker_fee_bps) / Decimal(10000)   # bps -> fraction
    price_inc = Price.from_str(_strip(str(inst.tick_size)));  price_prec = price_inc.precision
    size_inc  = Quantity.from_str(_strip(str(inst.step_size))); size_prec = size_inc.precision
    return CryptoPerpetual(
        instrument_id=instrument_id,
        raw_symbol=Symbol(inst.venue_symbol),
        base_currency=Currency.from_str(inst.base_asset),
        quote_currency=Currency.from_str(inst.quote_asset),
        settlement_currency=Currency.from_str(inst.quote_asset),
        is_inverse=False,
        price_precision=price_prec, size_precision=size_prec,
        price_increment=price_inc, size_increment=size_inc,
        ts_event=ts_ns, ts_init=ts_ns,
        multiplier=Quantity.from_int(1),
        min_notional=Money(inst.min_notional, Currency.from_str(inst.quote_asset)),
        margin_init=Decimal("1"),              # full notional/leverage initial margin; linearly scales it (LeveragedMarginModel: init=(notional/leverage)*margin_init)
        margin_maint=margin_maint,             # §4.5 — set tier-1 ratio, document the gap
        maker_fee=taker_fee, taker_fee=taker_fee,
        info={"display_symbol": inst.display_symbol},
    )
```

- **Fees are fractions** (`bps/10000`); `10 bps → 0.001`, `4 bps → 0.0004`. The fee **model** is
  `MakerTakerFeeModel()` with no args (rates come from the instrument) for the low-level engine.
- **Futures margin**: `margin_maint` from the smallest bracket tier (e.g. `0.005`). Nautilus uses a
  single flat `margin_maint` per instrument — not the tiered bracket table (§4.5).
- **Spot** (`binance_spot`, `yahoo`, `alpaca_stocks`, `custom_upload`, `dukascopy`, `mt5`): build
  `Equity` (stocks) / `CurrencyPair` (FX) / a generic spot instrument. Phase 1 supports
  `binance_spot` + `binance_futures` only; other venues raise `engine=nautilus unsupported venue`
  until Phase 4.

### 4.3 Venue naming

| Repo venue (`contracts.py`) | Nautilus `Venue` | InstrumentId example | Account type |
| :--- | :--- | :--- | :--- |
| `binance_spot` | `BINANCE` | `BTCUSDT.BINANCE` | `CASH` |
| `binance_futures` | `BINANCE` | `BTCUSDT-PERP.BINANCE` | `MARGIN` |
| `alpaca_stocks` | `ALPACA` (synthetic) | `AAPL.ALPACA` | `CASH` |
| `yahoo` | `YAHOO` (synthetic) | `AAPL.YAHOO` | `CASH` |
| `dukascopy` | `DUKASCOPY` (synthetic) | `EURUSD.DUKASCOPY` | `CASH` |
| `custom_upload` | `CUSTOM` (synthetic) | `{SYM}.CUSTOM` | `CASH` |
| `mt5` | `MT5` (synthetic) | `EURUSD.MT5` | `CASH` |

Synthetic venues are backtest-only (`add_venue(Venue("YAHOO"), ...)`), not live. `venue_symbol` in
artifacts strips `-PERP` and never includes the venue, matching legacy + Monte Carlo lookups.

### 4.4 Funding — NOT settled by 1.231.0; not simulated in Phase 1 (gated Phase 1.5)

**Verified:** the 1.231.0 backtest engine does **not** settle perpetual funding. There is no
funding simulation module (`backtest.modules` = `FXRolloverInterestModule` only). Feeding
`FundingRateUpdate` objects delivers `on_funding_rate` to strategies but never moves account cash.
Also **verified by probe: a `SimulationModule` registered via `add_venue(..., modules=[...])` never
receives `on_funding_rate` or `pre_process` from `BacktestEngine` — ONLY `process(ts_now)` is
called** (4× per bar, once per synthetic intra-bar update).

**Decision (Phase 1):** **the parity window ships WITHOUT funding simulation** on the low-level
`BacktestEngine` — consistent with §4.6, §6, §10.3 and §11. Record `"funding_model": "none"` in
`manifest.json`. Exclude funding from the parity window (§10.3 item 4). Do **not** claim funding is
modelled.

**Gated Phase 1.5 follow-up (`nt_engine/funding.py`, ~<300 lines):** implement
`FundingModule(SimulationModule)` that:

1. Preloads the `funding.parquet` series into a `ts_ns → rate` map (same lookup legacy
   `futures_engine.py` built) — **not** via `on_funding_rate`.
2. Overrides **only `process(self, ts_now)`**: when `ts_now` crosses a funding timestamp in the map,
   compute `funding = -signed_qty * mark_price * rate` from `self.portfolio.net_position(instrument_id)`
   (signed Decimal — `net_exposure` is unsigned, do not use it, §7.3) and apply it as a cash
   adjustment on the venue account.
3. Registers via `add_venue(..., modules=[FundingModule(FundingModuleConfig())])`, config subclassing
   `SimulationModuleConfig`.

**Gate — Phase 0 probe (must pass before Phase 1.5 starts):** confirm account cash can be
debit/credited from inside `SimulationModule.process(ts_now)` (probe `portfolio.update_account(...)`
/ synthetic `AccountState`; the account-level write API is not documented here). **If the probe
fails:** either (a) fall back to offline funding accrual — accrue funding in a post-run pass from
recorded fills + the funding map (recompute `equity`/`cash` in the artifact), noting
`"funding_model": "offline_accrual"` in `manifest.json`; or (b) accept the documented gap
(`"funding_model": "none"`). Never silently claim funding works — record which in `manifest.json`.

### 4.5 Margin / liquidation — be honest

- Legacy `futures_engine.py` liquidates at **tiered Binance maintenance margin** via
  `compute_maintenance_margin(brackets, notional)` using **mark price**.
- Nautilus `LeveragedMarginModel` (default for `AccountType.MARGIN`) locks margin at
  `(notional/leverage) * margin_maint` — flat per instrument — and on the low-level
  `BacktestEngine` **never liquidates** (no `liquidation_enabled` on `add_venue`).
- Liquidation **is** available only on the high-level `BacktestNode` via
  `BacktestVenueConfig(liquidation_enabled=True, liquidation_trigger_ratio=…,
  liquidation_cancel_open_orders=…)` (verified fields; defaults `False`, `1.0`, `True`).

**Runner decision (§6):** use the low-level `BacktestEngine` for Phase 1 (it is what the parity
harness and probes verified; simplest, no catalog dependency) and accept that **liquidation is not
simulated in v1**. Record `"liquidation_model": "none"` in `manifest.json`. If exact liquidation
parity becomes a requirement, migrate the runner to `BacktestNode` + `BacktestVenueConfig` in a
follow-up (Phase 1.5): that requires writing lake bars to a temporary Nautilus Parquet catalog or
feeding them through `BacktestDataConfig`, plus `ImportableFeeModelConfig`/string `book_type`
config details (all noted in §6). Do not claim tiered mark-price liquidation is achievable with
`LeveragedMarginModel` — it is not.

### 4.6 Fill semantics — signal-bar close, not t+1 (verified probe)

**Correction from review, verified by execution:** in the 1.231.0 bar backtest, a market order
submitted from `on_bar` on bar1 (`O=100 H=105 L=95 C=102`) fills at **`last_px=102.00` = bar1's
close**, with `ts_event = bar1's close time` (its `ts_init`), **not** the next bar's open. Nautilus
delivers the bar to `on_bar` only after it closes and matches the order against the four synthetic
intra-bar updates ending at the close. This is **not** lookahead (the bar is closed when delivered)
— it is a **signal-bar-close fill**, one bar earlier than legacy's t+1 open.

| Dimension | Legacy | Nautilus 1.231 (bar_execution=True) |
| :--- | :--- | :--- |
| Signal→fill timing | signal at bar `t` close → fill at `t+1` open | signal at bar `t` close → fill at bar `t` **close** |
| Intra-bar path | O→L→H→C / O→H→L→C, **SL-first** on ambiguity | bar split into 4 synthetic updates (vol/4, remainder on close); default O→H→L→C ordering |
| Slippage | +1 bps adverse, Decimal tick-rounded | none by default (`BestPriceFillModel`); custom fill model for bps |
| Fees | Decimal taker, ROUND_DOWN | `MakerTakerFeeModel` via `instrument.taker_fee` fraction |
| Funding | manual 8h at bar `ts` | not simulated in Phase 1 (§4.4; gated Phase 1.5) |
| Liquidation | tiered mark-price | not simulated on BacktestEngine (§4.5) |

**SL/TP brackets:** place the bracket **after** the entry fill (in `on_order_filled`), anchoring
`tp_price`/`sl_trigger_price` around the **actual fill price** (`event.last_px`). A bracket
submitted together with the entry is rejected if its SL trigger is "in the market" relative to the
current price (verified: SL 195 rejected with bid=ask=102). And pass `tp_post_only=False` to
`OrderFactory.bracket(...)` (its default is `True`, verified) so the TP `LIMIT` can execute against
the simulated book.

---

## 5. Strategy model

### 5.1 Built-in event-driven Nautilus `Strategy` (ports)

Port `sma_crossover` to `nt_engine/strategies/sma_crossover.py` as a real Nautilus `Strategy`
(first-party vetted code, registered by class path, **not** under the AST sandbox):

```python
from nautilus_trader.trading.strategy import Strategy
from nautilus_trader.model.identifiers import Venue
from nautilus_trader.model.objects import Currency

class SmaCrossoverStrategy(Strategy):
    def __init__(self, config, venue: Venue):
        super().__init__(config)
        self._venue = venue                  # Strategy has no self.venue — capture it
        self.fast, self.slow, self.pct_cash = ...
    def on_start(self):
        self.subscribe_bars(self._bar_type)
        self.request_bars(self._bar_type, start=..., end=..., callback=self._on_warmup)
    def on_bar(self, bar):
        # read self.cache.bars(self._bar_type)[-self.slow-1:] closes (or a registered EMA)
        # equity = self.portfolio.equity(venue=self._venue)[Currency.from_str("USDT")].as_decimal()
        # cross detection identical to legacy sma_crossover.on_bar
        # submit via self.order_factory.market(...)
```

Add a second built-in **4-EMA example** (`nt_engine/strategies/ema_cross_4.py`). Use
`nautilus_trader.indicators.ExponentialMovingAverage` + `register_indicator_for_bars`, or rolling
means over `self.cache.bars(...)` (simpler; cache holds a bounded deque, `bar_capacity` default
10k).

`History`/`BarContext`/`OrderIntent` are gone. In the Nautilus model:
- History → `self.cache.bars(bar_type)` or registered indicators.
- Position → `self.portfolio.net_position(instrument_id)`.
- Cash/equity → `self.portfolio.equity(venue=self._venue)[...].as_decimal()`,
  `self.cache.account(account_id).balances_total()`.
- `params` → your per-strategy `StrategyConfig` (msgspec struct) via the constructor.

### 5.2 `OrderIntent` → Nautilus orders

- Entry (BUY): `self.order_factory.market(instrument_id, OrderSide.BUY, quantity)`. Compute
  `quantity` from `pct_cash` using account cash and the last bar close (mirrors
  `max_affordable_qty`; Nautilus rounds via instrument precisions — always construct `Quantity` at
  `size_precision`).
- Exit (SELL): `self.order_factory.market(instrument_id, OrderSide.SELL, quantity)`.
- SL/TP: `self.order_factory.bracket(instrument_id, order_side, quantity,
  entry_order_type=OrderType.MARKET, tp_price=Price(...), sl_trigger_price=Price(...),
  tp_post_only=False)` → `self.submit_order_list(bracket)`. Submit **after** the entry fill (§4.6).

Order factory methods verified on `nautilus_trader.common.factories.OrderFactory`: `market`,
`limit`, `stop_market`, `stop_limit`, `bracket`, `trailing_stop_market`, `trailing_stop_limit`,
`market_to_limit`, `limit_if_touched`, `market_if_touched`.

### 5.3 Vectorized `generate_signals(df, params)` wrapper (custom scripts)

Custom scripts stay **vectorized-only**, gated by `quant_sdk/safety.py` AST allowlist + the prefix
canary. Run them in Nautilus via a **signal-replay wrapper** (first-party, NOT sandboxed):

```python
# nt_engine/strategies/signal_replay.py
class SignalReplayStrategy(Strategy):
    def __init__(self, config, signal_frame: dict[int, dict], venue: Venue): ...
    def on_bar(self, bar):
        sig = self.signal_frame.get(bar.ts_event)   # keyed by bar-OPEN ns
        # place entry/exit + SL/TP on the current (already-closed) bar
```

- **Precompute** `generate_signals(df, params)` once over the full DataFrame (inside the sandboxed
  subprocess, exactly as today), build a `{ts_open_ns: row}` map, inject into `SignalReplayStrategy`.
  The strategy reads only the current bar's key — causal by construction.
- **Sandbox boundary is explicit:** `generate_signals` is user code (still `safety.py`-validated +
  RLIMIT-sandboxed). `SignalReplayStrategy` and the precompute harness are first-party `nt_engine`
  code, never `exec`'d from user source, so they sit outside the AST allowlist.
- **Backtest-only**: never eligible for live (§5.4).

### 5.4 AST validation must skip built-ins (fix)

`job_runner.py:53` calls `validate_strategy_ast(source_code)` unconditionally; `safety.py`'s
allowlist excludes `nautilus_trader`/`nt_engine`, so a built-in Nautilus strategy's source would
fail validation. Fix:

- Add `is_builtin` (and `engine`) to the payload (§3.1). `worker/supervisor.py` sets `is_builtin`
  from `PythonScriptRow.is_builtin`.
- In `job_runner`, only run `validate_strategy_ast` for **custom** scripts
  (`if engine == "nautilus": skip AST entirely — strategy comes from the vetted registry by class
  path`; for `engine == "legacy"` and `is_builtin`, skip AST too, matching today's built-in SMA).
  Custom `generate_signals` scripts are always AST-validated regardless of engine.
- Live-only rule stays: `assert_live_script_allowed` (built-in only) + a **fixed registry** in
  `nt_engine/strategies/__init__.py` mapping `strategy_class` → importable path; the live node never
  `exec`s user source.

---

## 6. Backtest runner spec

`nt_engine/runner.py:run_nautilus_backtest(payload) -> BacktestResult`.

```python
from nautilus_trader.backtest.engine import BacktestEngine
from nautilus_trader.backtest.config import BacktestEngineConfig
from nautilus_trader.config import (DataEngineConfig, RiskEngineConfig, ExecEngineConfig, LoggingConfig)
from nautilus_trader.backtest.models import MakerTakerFeeModel, LeveragedMarginModel
from nautilus_trader.model.enums import AccountType, OmsType, BookType, PriceType
from nautilus_trader.model.identifiers import Venue, TraderId
from nautilus_trader.model.objects import Money, Currency

def run_nautilus_backtest(payload) -> BacktestResult:
    venue = Venue(venue_to_nt(payload["venue"]))
    engine = BacktestEngine(BacktestEngineConfig(
        trader_id=TraderId("BACKTESTER-001"),
        logging=LoggingConfig(log_level="ERROR"),      # suppress the multi-KB banner
        data_engine=DataEngineConfig(),
        risk_engine=RiskEngineConfig(bypass=True),
        exec_engine=ExecEngineConfig(),
        run_analysis=False,
    ))
    # 1. add_venue FIRST (add_instrument before add_venue raises InvalidConfiguration)
    is_futures = payload["venue"] == "binance_futures"
    engine.add_venue(
        venue=venue,
        oms_type=OmsType.NETTING,
        account_type=AccountType.MARGIN if is_futures else AccountType.CASH,
        starting_balances=[Money(initial_cash, Currency.from_str(base_currency(payload)))],
        base_currency=Currency.from_str(base_currency(payload)),   # per-venue, not hardcoded USDT
        default_leverage=Decimal(params.get("leverage", 5)) if is_futures else None,  # futures only
        margin_model=LeveragedMarginModel() if is_futures else None,  # futures only; MUST be None for CASH
        fee_model=MakerTakerFeeModel(),                            # NO kwargs — fees from instrument
        book_type=BookType.L1_MBP,
        bar_execution=True,                                        # REQUIRED for bar backtest
        bar_adaptive_high_low_ordering=False,
    )
    # 2. add_instrument AFTER add_venue
    engine.add_instrument(build_instrument(...))
    # 3. data + strategy + run
    engine.add_data(bars)
    engine.add_strategy(strategy)
    engine.run(start=start_dt, end=end_dt)
    fills = strategy.captured_fills        # from on_order_filled (§3.2)
    equity = strategy.recorded_points      # from on_bar (§3.2)
    return build_result(fills, equity, ...)
```

Decisions (with justification):

- `bar_execution=True` (mandatory for bar-based backtest); `bar_adaptive_high_low_ordering=False`
  (default O→H→L→C ordering). Legacy's **SL-first** rule has no Nautilus equivalent — accept (§4.6).
- `AccountType.MARGIN` for perps (`LeveragedMarginModel`), `CASH` for spot. `OmsType.NETTING`.
- **Base currency is per-venue/instrument, not hardcoded `USDT`** (CME/IBKR = USD, NSE = INR, etc.).
  Derive from the instrument `quote_asset` (and a small venue→base-currency map for Phase 4).
- Fees: `MakerTakerFeeModel()` (no args). Rates come from `instrument.maker_fee`/`taker_fee`
  (§4.2).
- **Slippage**: legacy +1 bps adverse is not reproduced by `BestPriceFillModel`. Parity harness runs
  `slippage_bps=0` on the legacy side (§10). A `BpsSlippageFillModel(FillModel)` in `nt_engine/fill.py`
  (override `is_slipped`/price) is an optional Phase 1.5 follow-up.
- **Funding/liquidation**: **neither is simulated in Phase 1** on the low-level engine (§4.4/§4.5);
  record `"funding_model": "none"` / `"liquidation_model": "none"` in `manifest.json`. Funding is a
  gated Phase 1.5 follow-up (§4.4). If liquidation parity is later required, migrate to
  `BacktestNode` + `BacktestVenueConfig(liquidation_enabled=True,
  liquidation_trigger_ratio=..., liquidation_cancel_open_orders=True)`; that path requires
  `fee_model=ImportableFeeModelConfig(fee_model_path="nautilus_trader.backtest.models.MakerTakerFeeModel",
  config_path="nautilus_trader.config.MakerTakerFeeModelConfig", config={})`, `book_type="L1_MBP"`
  (string, not enum), and lake bars written to a temporary Nautilus Parquet catalog (or a
  `BacktestDataConfig`-compatible loader) — verified these are the exact snags. Schedule it as
  Phase 1.5 only if asked.
- **Metrics**: keep `metrics.py` (§3.3). **Do not** switch to `PortfolioAnalyzer`.
- **Sandbox interaction**: `worker/sandbox.py` caps child output at 262,144 bytes and applies
  `RLIMIT_CPU`/optional `RLIMIT_AS`. Nautilus imports `pandas/numpy/pyarrow/uvloop` and prints a
  multi-KB banner by default → set `LoggingConfig(log_level="ERROR")` (§6 example) so logs don't
  blow the 256 KB stdout cap. **Never set `RLIMIT_AS`** for the Nautilus subprocess (Rust/pyarrow
  allocate large virtual address space and will trip a low AS cap). `RLIMIT_CPU` counts CPU-seconds,
  not wall-clock; the Rust matching engine uses threads which **do** consume CPU time — measure the
  cold-import + run time in Phase 0 and set `run_timeout_seconds`/CPU limit accordingly (note the
  measured number in the Phase 0 README; the supervisor's `make_rlimit_preexec(cpu_seconds=...)`
  currently derives from `run_timeout_seconds`).

Artifacts: same `save_backtest_artifacts(...)` (§3.3 `is_close` edit is Phase 1); add
`metadata["engine"]="nautilus"`,
`metadata["nt_version"]=nautilus_trader.__version__`, `metadata["funding_model"]`,
`metadata["liquidation_model"]`. `job_runner` return stays `{"metrics": asdict(result.metrics)}`.

---

## 7. Live automation spec (Phase 3)

### 7.1 Process & config (corrected TradingNode wiring)

`nt_engine/live_node.py` run as `python -m nt_engine.live_node --run-id <id>`. It is **not**
imported by FastAPI. **`TradingNode` has no `add_strategy`/`add_instrument_provider`** (verified) —
use factories + `node.trader.add_strategy`:

```python
from nautilus_trader.live.node import TradingNode
from nautilus_trader.live.config import TradingNodeConfig
from nautilus_trader.config import LiveDataEngineConfig, LiveRiskEngineConfig, LiveExecEngineConfig
from nautilus_trader.adapters.binance import BinanceDataClientConfig, BinanceExecClientConfig, BinanceInstrumentProviderConfig
from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory, BinanceLiveExecClientFactory
from nautilus_trader.adapters.binance.config import BinanceAccountType, BinanceEnvironment
from nautilus_trader.model.identifiers import InstrumentId, TraderId, Venue

config = TradingNodeConfig(
    trader_id=TraderId("LIVE-001"),
    data_engine=LiveDataEngineConfig(),
    risk_engine=LiveRiskEngineConfig(),
    exec_engine=LiveExecEngineConfig(reconciliation=True, reconciliation_lookback_mins=60),
    # dict keys MUST match the factory registration names below ("BINANCE")
    data_clients={"BINANCE": BinanceDataClientConfig(
        api_key=key, api_secret=secret,
        account_type=BinanceAccountType.USDT_FUTURES,
        environment=BinanceEnvironment.DEMO,           # see URL note below
        instrument_provider=BinanceInstrumentProviderConfig(
            load_ids=frozenset({InstrumentId.from_str("BTCUSDT-PERP.BINANCE")}),  # MUST be a frozenset — a set crashes build() with TypeError: unhashable type: 'set'
        ),
    )},
    exec_clients={"BINANCE": BinanceExecClientConfig(
        api_key=key, api_secret=secret,
        account_type=BinanceAccountType.USDT_FUTURES,
        environment=BinanceEnvironment.DEMO,
    )},
)
node = TradingNode(config=config)
node.add_data_client_factory("BINANCE", BinanceLiveDataClientFactory)
node.add_exec_client_factory("BINANCE", BinanceLiveExecClientFactory)
node.build()                                   # missing factories do NOT raise — they silently no-op
node.trader.add_strategy(SmaCrossoverStrategy(...))   # takes no client_id
await node.run_async()
```

- **`node.trader.add_strategy(strategy)`** — no `client_id` arg (verified).
- **Instrument provider config goes inside `BinanceDataClientConfig(instrument_provider=...)`**
  (verified field), not via a node method.
- **A missing factory does not raise** — `build()` logs and silently runs with zero clients. Wire the
  factories and keep the dict-key casing identical ("BINANCE").

**Binance TESTNET/DEMO URL mismatch (verified):** in 1.231.0, `TESTNET` maps HTTP to
`demo-fapi.binance.com` + WS `stream.binancefuture.com`, while `DEMO` maps HTTP to
`demo-fapi.binance.com` + WS `demo-fstream.binance.com` (LIVE = `fapi`/`fstream`). Binance's
USD-M testnet historically lives on `testnet.binancefuture.com`. **Pick `BinanceEnvironment.DEMO`,
or pass explicit `base_url_http`/`base_url_ws` overrides matching the account you actually
provisioned**, and make URL parity a Phase 3 smoke check (the existing `binance_live.py` uses
`BINANCE_FUTURES_TESTNET = "https://testnet.binancefuture.com"` — reconcile these two sources of
truth).

- **Credentials**: decrypt `BrokerCredentialRow.encrypted_payload` via
  `brokers/credentials.decrypt_credentials` (master keyfile/`QUANT_MASTER_KEY`), pass
  `api_key`/`api_secret` into the client configs, never print them.
- **Testnet vs live** is `BinanceEnvironment` only (plus URL overrides if needed).

### 7.2 Warmup

`Strategy.on_start` calls `self.request_bars(bar_type, start=<now-warmup>, end=<now>,
callback=self._on_warmup)` (verified signature). Prime indicator/rolling state in the callback;
guard order emission with a `self._warm=False` flag flipped at end of warmup.

### 7.3 RiskGuard + kill switch (fix the gaps)

The node opens its own Postgres session (`create_session_factory`) and enforces `risk_guard.py`
before every submission. Four gaps to fix (all verified):

1. **Current exposure must come from Nautilus, not the reconciliation table.**
   `compute_live_position_notional` reads `LiveOrderReconciliationRow` — which the Nautilus node
   never writes. Pass `current_position_notional` as a **signed** Decimal:
   `self.portfolio.net_position(instrument_id) * reference_price` (verified:
   `Portfolio.net_position(instrument_id, account_id=None)` returns a signed
   `Decimal('-1.000')`). **Do NOT use `Portfolio.net_exposure(instrument_id)`** — verified it
   returns an **unsigned** `Money` (`Money(100, USDT)` for a −1.0 BTC short), which would defeat
   the `bidirectional=True` short limit check.
2. **Pass `bidirectional=True`** for perps (default `False` means a SELL never increases projected
   exposure, and shorts would evade `max_position_notional`). With `bidirectional=True`,
   `validate_pre_trade_risk` computes `projected = abs(current_position_notional + signed_delta)`
   — so a **signed** `current_position_notional` is required; an unsigned input makes shorts
   bypass the limit.
3. **Enforce `assert_live_script_allowed` unconditionally.** Today it only runs under
   `if script_id is not None and not cfg.allow_custom_scripts_live`; `routes_live.py:85` is the only
   place forcing the flag `False`. Fix `validate_pre_trade_risk` to always assert built-in/vetted
   when `script_id` is provided, and have the node pass `script_id` on every order.
4. **Run validation for order lists too**, not just single orders. The SL/TP bracket is an
   `OrderList` (`submit_order_list`) — validate the entry leg before submitting the list, and
   validate/cancel on the `OrderList` path symmetrically.

Keep `LiveRiskEngineConfig(max_notional_per_order={"BTCUSDT-PERP.BINANCE": int(max_order_notional)})`
as a second, Nautilus-native defense-in-depth layer. Verified: `max_notional_per_order` is
`dict[str, int]` — per instrument-id string → **int** notional (no `Decimal`/`Money`), so cast.
Kill switch: poll `RiskGuardConfigRow.kill_switch_active` each `on_bar`; when set,
`self.cancel_all_orders(...)` + stop submitting. `/api/live/kill-all` (unchanged) sets the same flag.
Clock sync: reuse `brokers/binance_signing.check_clock_sync` before first submit during Phase 3
(it disappears with the manual path in Phase 3.5 — the Binance adapter handles its own exchange
time sync, so drop this call then).

**`brokers/risk_guard.py` is an edited file in Phase 3** (the four fixes above).

### 7.4 Cache / state store

Phase 3 uses **in-memory cache** (`CacheConfig(database=None)`): no new infra, and
`LiveExecEngineConfig(reconciliation=True)` recovers orders/positions from the venue on restart.
Upgrade to Redis (`DatabaseConfig(type="redis", host=..., port=6379)`, Redis ≥ 6.2) only in a later
phase. Do **not** add Redis to docker-compose in Phase 3.

### 7.5 Persistence + WS (direction-aware, not spot-only)

On every `OrderFilled` / `PositionOpened` / `PositionChanged` / `PositionClosed`, mirror into
Postgres via a **new `nt_engine/persistence.py`** — do **not** reuse the spot-only helpers
(`paper_state.py` / `paper_queries.py` hardcode `side="LONG"`, `margin=0`, long-only PnL):

- Map `PositionOpened`/`Position` → `PositionRow` with `side="LONG"`/`"SHORT"` from
  `position.side` (not always `"LONG"`), `avg_entry=position.avg_px_open`, `qty=position.quantity`,
  and a margin/contract-size populated from the instrument (not `0`).
- `FillRow.source` from the order type (§3.2); `FillRow.exchange_trade_id` from `event.trade_id`.
- Update `AccountRow.cash`/`initial_cash` for the live account; write `LedgerEntryRow` with the
  correct sign for shorts.
- Broadcast the WS payloads (§3.6) through the loopback relay.

`/api/live/{account,orders,positions,fills}` use these same direction-aware mappers (§3.5).

### 7.6 Startup reconciliation / crash recovery (idempotent)

- On start, `exec_engine.reconciliation=True` reconciles external orders/positions from Binance REST
  against the cache, generating missing order/position state.
- On `kill -9`/crash, the in-memory cache is empty; restart reconciliation rebuilds it from the
  venue, and `nt_engine/persistence.py` re-syncs Postgres **idempotently** using the new unique
  keys: deterministic order id from `client_order_id` (unique per `(account_id, client_order_id)`)
  and `fills.exchange_trade_id` (unique) — so a re-sync never duplicates rows. Derive deterministic
  `OrderRow.id`/`FillRow.id` from these fields (e.g. UUIDv5 of `client_order_id`), not server-gen.
- Record `live_strategy_runs.status` transitions (`starting→running`, `stopping→stopped`, `failed`
  + `error_message`) for UI health.

### 7.7 Lifecycle + API wiring

- FastAPI `POST /api/live/strategy` writes the `live_strategy_runs` row and spawns the node as a
  detached subprocess managed by `nt_engine/live_supervisor.py` (start/stop/kill; PID file +
  status polling). FastAPI stays stateless; only the supervisor owns the child.
- `POST /api/live/strategy/{id}/stop` signals the node (file flag or loopback endpoint it polls);
  node cancels open orders and exits; supervisor records `stopped`.
- **Single strategy per process** (one `TradingNode` = one trader + one strategy + one account).
  Multiple strategies = multiple processes.

### 7.8 Manual `/api/live/orders` fate

Keep `routes_live.py` + `binance_live.py` + `binance_signing.py` **during** Phase 3 (the existing
`LiveRiskOpsTab` depends on them). The manual REST path uses the `live_order_reconciliations`
state machine; the Nautilus node writes `orders`/`fills`/`positions`. They must **not** trade the
same account/symbol simultaneously. The manual path is deleted in **Phase 3.5** (§9) once the node
has been proven (§7.7/§10.6): delete `binance_live.py` + `binance_signing.py`, the manual
`/api/live/orders` + `/api/live/reconcile` endpoints, and their tests; keep `/api/live/kill-all`,
`/api/live/risk-config`, `/api/live/credentials` (they are still used).

---

## 8. Multi-asset roadmap

| Phase | Scope | Data feed (backtest) | Execution (live) |
| :--- | :--- | :--- | :--- |
| **A** | Binance USD-M perps | own Parquet lake + funding/mark/brackets | Nautilus Binance adapter (DEMO/TESTNET first, then LIVE) |
| **B** | Stocks spot | own Parquet lake (Alpaca/Yahoo/upload) | Nautilus `interactive_brokers` adapter (IBKR) |
| **C** | FX & commodities futures | FX: own lake (Dukascopy/MT5) or Databento; futures: IBKR / Databento | Nautilus `interactive_brokers` adapter (IBKR futures) |
| **C-opt** | MT5 automation | own lake (mt5 bridge) | **No Nautilus MT5 adapter.** Custom `ExecClient` adapter (large effort) — do NOT assume it exists; keep MT5 data-only unless explicitly funded. |

Adapter facts (verified `nautilus_trader.adapters.*` in 1.231.0): binance, bybit, okx, kraken,
deribit, dydx, hyperliquid, **interactive_brokers** + `interactive_brokers_pyo3`, databento,
betfair, polymarket, tardis, bitmex, architect_ax, sandbox. **No alpaca, no mt5, no coinbase.**

**IBKR requires an extra dependency (verified):** importing `interactive_brokers` or
`interactive_brokers_pyo3` raises `ModuleNotFoundError: No module named 'ibapi'` — the official
`ibapi` package (or IBKR's gateway SDK) must be installed. Phase 4 must own that dependency + the
IB Gateway/TWS process lifecycle + credentials, not assume it "just works".

**Phase 4 is not yet designed.** Do not promise stocks/futures/FX/commodities in this plan. Before
Phase 4 starts, it needs its own design doc covering: futures contract expiry/rollover
(`FuturesContract` + continuous-futures stitching), exchange sessions/calendars (already partly in
`data/calendars.py`), corporate actions for spot stocks (already partly in
`data/corporate_actions.py`), IB Gateway/TWS lifecycle + credentials, and the paid Databento vs
own-lake data decision. **Cut Phase 4 in the plan down to a "design Phase 4 first" gate** (see §9.4).

---

## 9. Phased build plan for Gemini Code

### Phase 0 — Spike (prove engine + measure, no production code)

- **Goal**: run Nautilus on frozen lake data, dump the same artifacts, measure sandbox overhead.
- **Data prerequisite (the lake does NOT have futures data — verified):** `data/candles/` has only
  `binance_spot/{BTCUSDT,TIAUSDT}` (1m); `data/futures/um/` has only `COOKIEUSDT`; `importer.py`
  seeds no `binance_futures` instruments. **Either** (a) spike on `binance_spot BTCUSDT 1m`
  resampled to `1h` (no futures features, simplest — use this first), **or** (b) download
  `BTCUSDT binance_futures 1h` + funding/mark/brackets and register the instrument via the existing
  ingest paths (`POST /api/futures/ingest`, `quant download`, and a manual `Instrument` row for
  `binance_futures:BTCUSDT`). State which in the spike README.
- **Files (scratch, `scripts/nt_spike/`)**: `spike_nautilus.py` (lake→bars→CryptoPerpetual→
  SMA-crossover→fills/equity), `compare.py` (legacy vs Nautilus diff table), `README.md` (dataset,
  measured cold-import+run seconds, diffs).
- **Commands**: `uv run --project backend python scripts/nt_spike/spike_nautilus.py`; `.../compare.py`.
- **Parity method**: compare trade count/timing, per-trade PnL, equity shape. Expect the §4.6 diffs
  (signal-bar-close vs t+1, SL-first absence, fee rounding, no funding/liquidation).
- **Also verify in Phase 0** (exact commands): (1) the `uv lock --project backend &&
  uv sync --project backend` numpy/numba/scipy resolution (§1); (2) `uv run --project backend mypy
  backend/src` strict passes on a minimal `nt_engine` stub (py.typed present, stubs untested);
  (3) `BacktestNode` + `BacktestVenueConfig(liquidation_enabled=True)` liquidation behavior probe;
  (4) the `SimulationModule.process(ts_now)` account-cash write probe for funding (§4.4) — confirm
  cash can be debited/credited from inside `process()`; on pass, Phase 1.5 implements `FundingModule`
  from a preloaded funding map, on fail fall back to offline accrual or document the gap;
  (5) `alembic -c database/alembic.ini current` reports `0003_phase6_futures_risk_live` before you
  write 0004; (6) confirm migration tests run against Postgres 16 only — the backend `tests/` suite
  is Postgres-backed (`conftest.py` `create_all` on a Postgres test DB), but a few data/CSV tests
  (`test_phase2_data_sources.py`, `test_csv_import_and_inventory.py`) use in-memory SQLite; 0004's
  partial unique index (`CREATE UNIQUE INDEX ... WHERE ...`) is Postgres-compatible and **must not**
  be exercised on SQLite — if a SQLite test path ever touches it, make the index SQLite-compatible
  (`sqlite_where=`) or force Postgres for that test.
- **Proof**: spike runs green; diff table shows only §4.6-class differences; measured sandbox CPU
  number recorded.

### Phase 1 — `nt_engine` package + `engine` flag (parity window)

- **Files to create** (each <300 lines): `nt_engine/__init__.py`, `timeframes.py`, `venues.py`,
  `instruments.py`, `bars.py`, `result.py` (**only the `BacktestResult` DTO** — §3.3),
  `result_mapping.py`, `strategies/{__init__,base,sma_crossover,ema_cross_4,signal_replay}.py`,
  `runner.py`.
- **Files to modify**: `quant_engine/execution/types.py` (add `is_close: bool = False` to
  `FillRecord` — the ONE canonical class, §3.3), `quant_engine/metrics.py` (`is_close` rule; keep
  its `FillRecord` import), `quant_engine/backtest/artifacts.py` (**type `result` as the
  `BacktestResultLike` Protocol — do NOT repoint to a concrete `BacktestResult` class in Phase 1,
  §3.3 — and add `"is_close": f.is_close` to `trades_payload`**, §3.2/§3.3),
  **`quant_engine/db/models.py` + `quant_engine/db/models_trading.py`** (`BacktestRunRow.engine`,
  `LiveStrategyRunRow`, `FillRow.exchange_trade_id`, partial unique indexes — §3.4; test schema
  comes from `Base.metadata.create_all`), **`worker/research_runner.py`**
  (SELL-only → `is_close` filter, §3.3), `api/routes_backtests.py` (engine flag), **`worker/queue.py`
  (`ClaimedJob.engine` + `claim_next_job`), `worker/supervisor.py` (`_build_job_payload` engine +
  is_builtin), `worker/job_runner.py` (dispatch + AST skip + move futures guard)**,
  `api/routes_research.py` **and** `routes_backtests.py` (`SDK_VERSION` repoint — keep the symbol
  re-exported from `quant_engine.backtest` until Phase 2, or import from its new home),
  `backend/pyproject.toml` (dependency + `nt_engine` in wheel `packages` + mypy `packages`),
  `database/migrations/versions/0004_nt_engine.py` (new, §3.4).
- **Funding**: Phase 1 ships **without** funding simulation (`"funding_model": "none"`); no
  `nt_engine/funding.py` in Phase 1 (§4.4).
- **Tests (new)**: `backend/tests/test_nt_bars.py`, `test_nt_instruments.py`,
  `test_nt_result_mapping.py` (synthetic `OrderFilled`/`Position` replay, no network),
  `test_nt_parity.py` (frozen fixture, §10).
- **Proof**:
  ```bash
  uv run --project backend ruff check backend
  uv run --project backend ruff format --check backend
  uv run --project backend mypy backend/src backend/tests
  uv run --project backend pytest backend/tests
  ```
  plus an end-to-end: submit a backtest with `engine="nautilus"`, confirm artifacts parse and
  render in the Backtester UI unchanged.
- **Docs**: `docs/TRADING_ENGINE.md`, `docs/DATA_LAYER.md`, `docs/testing/FEATURE_MAP.md`,
  `docs/ARCHITECTURE.md`, `AGENTS.md` §7 cross-ref.
- **Commit**: `feat(engine): add nt_engine Nautilus backtest runner behind engine flag`.

### Phase 1.5 — optional funding follow-up (gated)

- **Gate**: only starts if the Phase 0 `SimulationModule.process(ts_now)` account-cash probe passes
  (§4.4). If it fails, skip to the offline-accrual fallback (post-run pass over fills + funding map)
  or accept the documented gap (`"funding_model": "none"`).
- **Files**: create `nt_engine/funding.py` (`FundingModule(SimulationModule)` + `FundingModuleConfig`,
  preloaded funding map, only `process(ts_now)` overridden); register via
  `add_venue(..., modules=[...])` for `binance_futures` only. No `on_funding_rate` / `pre_process`
  overrides — verified the `BacktestEngine` never calls them on modules.
- **Manifest**: record `"funding_model"` (`"simulation_module"` | `"offline_accrual"` | `"none"`).
- **Commit**: `feat(engine): gate funding SimulationModule behind Phase 0 cash-write probe`.

### Phase 2 — Cutover: default `nautilus`, delete legacy *backtest* code only

- **Files to modify**: `routes_backtests.py` (default `"nautilus"`), `worker/job_runner.py` (remove
  legacy dispatch — this also drops the `from quant_sdk.strategies.sma_crossover import
  SmaCrossoverStrategy, generate_signals` import at line ~31, and repoints the
  `verify_vectorized_prefix_canary` import at line ~21 to its new home), **`quant_sdk/canary.py`
  (new, ~40 lines)**: extract `verify_vectorized_prefix_canary` from `causality.py:139` with zero
  legacy imports (stdlib + polars only — it is currently entangled with
  `backtest.engine`/`quant_sdk.context`/`quant_sdk.strategy` in `causality.py:12-20`),
  **`quant_engine/db/importer.py`**
  (repoint `seed_builtin_scripts`' `from quant_sdk.strategies import sma_crossover` at line ~20 to
  `nt_engine/strategies/sma_crossover.py`), **`quant_engine/cli.py`** (its `quant backtest` command
  imports deleted names — repoint to `nt_engine` or mark `quant backtest` legacy-only and update
  imports), `quant_engine/backtest/__init__.py` and `quant_sdk/__init__.py` (drop deleted names,
  keep `SDK_VERSION`/`save_backtest_artifacts`/`universe` re-exported).
- **Files to delete (ONLY these)**: `quant_engine/backtest/{engine,futures_engine,causality}.py`
  (delete `causality.py` **only after** `verify_vectorized_prefix_canary` has been extracted to
  `quant_sdk/canary.py` and all callers repointed),
  `quant_sdk/{strategy,context}.py`, **`quant_sdk/strategies/sma_crossover.py`** (it imports
  `BarContext`/`OrderIntent`/`Strategy` from the deleted shim — delete all three together, only
  after the `importer.py` repoint). **Do NOT delete `quant_engine/execution/*`** (PaperBroker's
  fill engine), `quant_sdk/safety.py`, or `quant_sdk/canary.py`.
- **Builtin script + Python Scripts editor**: once `seed_builtin_scripts` stores the Nautilus
  `nt_engine/strategies/sma_crossover.py` in `PythonScriptRow.source_code`, the editor's
  `Validate AST` path breaks (`api/routes_scripts.py:54-65` rejects `nautilus_trader` imports and
  requires a top-level `generate_signals`; `tests/e2e/api-mode.spec.ts:76-80` clicks
  `Python Scripts → Validate AST` and asserts the pass banner). Phase 2 must edit:
  `api/routes_scripts.py` (if the row is `is_builtin` → skip the allowlist/`generate_signals` AST
  check, return a builtin pass; only custom scripts get AST validation),
  `src/pages/trading/backtester/PythonScriptModal.tsx` (builtin rows read-only, `Validate AST`
  disabled or validates a vectorized template), and update `tests/e2e/api-mode.spec.ts` so the
  default validation flow still passes. Keep a vectorized example script as the editor's default
  (or the builtin row's companion `generate_signals` function) so the e2e click still asserts a pass.
- **Tests**: delete `test_causality_and_oracle.py`; **keep** `test_fill_core_golden.py` (FillCore is
  PaperBroker's engine — but remove its backtest-engine imports
  `run_on_bar_backtest`/`OrderIntent`/`Strategy`, keeping the pure `apply_execution_event` cases);
  update `test_phase4_paper_broker.py` / `test_phase6_futures_risk_live.py` imports where they pull
  deleted backtest names (they import `run_futures_backtest`/`run_on_bar_backtest` — repoint those
  specific assertions or drop them).
- **Proof**: full backend gate + `npm run typecheck && npm run lint && npm test && npm run build` +
  `node scripts/scope_check.mjs`. Monte Carlo on a Nautilus run returns the same shape.
- **Migration gate**: verify 0004's partial unique indexes (`CREATE UNIQUE INDEX ... WHERE ...`) are
  tested on **Postgres 16**, and that the ORM `Index(..., postgresql_where=..., sqlite_where=...)`
  creates cleanly on the SQLite `create_all` tests (`test_phase2_data_sources.py`,
  `test_csv_import_and_inventory.py` — both use SQLite; a Postgres-only `WHERE` clause will not
  apply there without `sqlite_where`, §3.4 / §Phase 0 gate 6).
- **Docs**: update every §7 cross-referenced doc; run the `grep -rn docs/` gate for stale
  `FillCore`/`OrderIntent`/`BarContext`/`run_on_bar_backtest` references.
- **Commit**: `refactor(engine): cut over to NautilusTrader, delete legacy backtest engine`.

### Phase 3 — Live node + API + minimal UI

- **Files to create**: `nt_engine/live_node.py`, `live_supervisor.py`, `persistence.py`, `ws_bridge.py`
  (or loopback relay in `api/`), `strategies/base.py` (RiskGuarded base).
- **Files to modify**: `api/routes_live.py` (start/stop/status + `/live/account` aliases +
  `/live/ws-relay`), `api/app.py` (mount relay), **`brokers/risk_guard.py`** (§7.3 fixes),
  `src/services/api/liveClient.ts`, `src/pages/trading/backtester/LiveRiskOpsTab.tsx`.
- **Tests**: `backend/tests/test_nt_live_supervisor.py` (start/stop/kill-9 recovery, mocked node),
  `test_nt_persistence.py` (event→row, direction-aware), `test_nt_ws_relay.py` (loopback + token).
  Live exchange smoke is `@pytest.mark.integration` only.
- **Proof**: gate commands + manual testnet/DEMO smoke (§10.6). UI shows live account state.
- **Docs**: `docs/TRADING_ENGINE.md`, `docs/DATA_LAYER.md`, `docs/ARCHITECTURE.md`.
- **Commit**: `feat(live): Nautilus live node for Binance USD-M (DEMO/testnet)`.

### Phase 3.5 — post-live cleanup (after the node has been proven live)

Run this as a small dedicated PR **after** the live node has traded DEMO/testnet cleanly for a
week (and reconciled after at least one restart):

- **Delete the manual REST live path**: `brokers/binance_live.py`, `brokers/binance_signing.py`;
  remove the manual `POST /api/live/orders` + `POST /api/live/reconcile` endpoints and their
  `routes_live_schemas.py` request models; drop `from brokers.binance_signing import ...` in
  `routes_live.py`; remove the Phase 3 clock-sync reuse in `nt_engine/strategies/base.py` (the
  Binance adapter syncs time itself).
- **Rewire the surviving `/api/live/*` routes to stop importing the deleted files** (they do
  today: `routes_live.py:20-29,158-193,263-287`):
  - `POST /api/live/kill-all` — keep the endpoint, **drop `cancel_all_live_orders` REST**. New
    behaviour: (1) set `RiskGuardConfigRow.kill_switch_active = True`; (2) signal the running live
    node (file flag / loopback call, same mechanism as `/api/live/strategy/{id}/stop`) to
    `cancel_all_orders` and halt; (3) return a new fixed contract
    `{"kill_switch_active": True, "node_notified": <bool>, "local_records_canceled": <int>}`.
    The node, not FastAPI, talks to Binance. Update the endpoint test assertions and
    `liveClient.ts` / `LiveRiskOpsTab.tsx` if they read the old keys.
  - `GET /api/live/clock-check` — **remove** it (and its UI button if present); the Binance
    adapter handles time sync, and the route's only dependency was `binance_live.check_clock_sync`
    + `ClockDriftError`. (If a manual drift tool is still wanted, reimplement a tiny `httpx` GET
    `/fapi/v1/time` directly in `routes_live.py` — no `binance_live` import.)
  - `GET /api/live/orders` (optional) — if kept for the audit list, inline or move
    `to_reconciliation_dict` into `routes_live.py` / a small `api/live_serializers.py` (it lives
    in `binance_signing.py`). If retired, drop the route + `LiveOrderReconciliationRow` reads and
    update `LiveRiskOpsTab.tsx` / `liveClient.ts`.
  - Delete the now-unused `_venue_base_url` / `BINANCE_SPOT_TESTNET` / `BINANCE_FUTURES_TESTNET`
    imports from `routes_live.py` (only used by the removed manual order path).
- **Keep**: `/api/live/kill-all` (rewired), `/api/live/risk-config`, `/api/live/credentials`, and
  `risk_guard.py` (now wired into the live node).
- **Tests**: delete `test_phase6_futures_risk_live.py` cases that exercise the deleted manual
  order/reconcile helpers; **update the kill-all response assertions to the new contract above**
  and delete clock-check tests; keep RiskGuard + credentials tests and `@pytest.mark.integration`
  live smoke.
- **Docs**: `docs/TRADING_ENGINE.md` §6 rewritten to describe the Nautilus live node only;
  `docs/ARCHITECTURE.md` routing index updated; grep gate for `binance_live`/`binance_signing`/
  `/api/live/orders`/`/api/live/clock-check`.
- **Do NOT touch**: `quant_engine/execution/*` + `brokers/paper*.py` (PaperBroker — see §14),
  `quant_sdk/safety.py`, research modules, MT5 bridge.
- **Proof**: `npm run verify:all` + `scope_check.mjs`; live DEMO smoke retest (§10.6).
- **Commit**: `refactor(live): delete manual Binance REST path after Nautilus node cutover`.

### Phase 4 — Multi-asset (design gate first)

- **Gate**: produce a `docs/MULTI_ASSET_DESIGN.md` covering rollover/continuous futures, sessions/
  calendars, corporate actions, IB Gateway/TWS lifecycle + credentials, and Databento-vs-lake data —
  **before** any code. Phase 4 code only starts once that doc exists and is agreed.
- **Files (after gate)**: `nt_engine/instruments.py` gains `build_equity`, `build_currency_pair`,
  `build_futures_contract`; `nt_engine/adapters/ibkr.py` (config wrappers, `ibapi` dep); lake feed
  wiring per venue; per-venue base-currency map (§6).
- **Tests**: instrument-construction per asset class; parity per venue.
- **Docs**: `docs/TRADING_ENGINE.md` + `docs/DATA_LAYER.md` multi-asset sections.
- **Commit**: `feat(multi-asset): IBKR stocks/futures + FX instrument support` (only after the gate).

---

## 10. Test & parity plan

### 10.1 Frozen fixture

Freeze a small fixture in `backend/tests/fixtures/btcusdt_1h_small.parquet` (or checked-in CSV) —
e.g. 2,000 consecutive `BTCUSDT` `1h` bars from a month you have locally. Use it for all unit
tests (no network, no lake). For the parity harness, use a larger real window.

### 10.2 Side-by-side harness (revised timing expectations)

`backend/tests/test_nt_parity.py` (Phase 1) runs legacy and Nautilus on the same frozen fixture with
`slippage_bps=0` on both sides and asserts:

- Same trade count and sides. **Entry/exit bar indices will differ by one bar** (Nautilus fills at
  the signal bar's close; legacy fills at the next bar's open — §4.6). Assert on the *signal* bar,
  not the fill bar: for each Nautilus fill, its signal bar index == legacy's signal bar index; the
  fill *price* differs by design (close vs next-open).
- Per-trade realized PnL within a tolerance (e.g. ±0.5% — fee rounding float vs Decimal, plus the
  close-vs-open price difference).
- Equity-curve shape correlation > 0.99 (shape, not absolute — timing + fee rounding shift it).

### 10.3 Expected diffs (and how to explain each)

1. **Fill timing**: Nautilus fills at the signal bar's **close**; legacy at the next bar's **open**.
   A one-bar, one-price difference on every trade — the dominant, explainable diff.
2. **SL-first vs O→H→L→C**: legacy resolves same-bar SL+TP as SL-first; Nautilus uses bar path
   ordering. A bar where both hit produces a different fill.
3. **Fee rounding**: legacy Decimal `ROUND_DOWN` to 1e-8; Nautilus float/Decimal at currency
   precision → ±1e-8 per fee.
4. **Funding**: legacy settles 8h funding; Nautilus Phase 1 does not (§4.4) → equity paths diverge
   on funding-heavy windows. Exclude funding from the primary parity window (or zero it) and test
   the gated Phase 1.5 funding module separately.
5. **Liquidation**: legacy tiered mark-price liquidation; Nautilus v1 none (§4.5) → backtests that
   liquidate in legacy will not in Nautilus. Exclude liquidation from parity.

### 10.4 Unit tests (no network)

- `test_nt_bars.py`: df→`Bar` (ts_event/ts_init ns, OHLC at tick precision, volume at size
  precision, timeframe step validity).
- `test_nt_instruments.py`: `Instrument` row → `CryptoPerpetual` (fee fraction, precision from
  normalized tick/step, notional).
- `test_nt_result_mapping.py`: synthetic `OrderFilled`/`Position` replay → `FillRecord` fields,
  including `is_close` for a short close (BUY with realized_pnl).
- `test_nt_parity.py`: §10.2.

### 10.5 Artifact schema snapshot test

`backend/tests/test_artifact_schema_snapshot.py`: run one Nautilus backtest on the fixture, write
artifacts, assert the **full 15-field `trades.json` contract** (fill_id, venue_symbol, side, source,
time, raw_price, fill_price, qty, notional, fee, realized_pnl, position_qty_after, avg_entry_after,
cash_after, `is_close`) and the exact key sets of `metrics.json`, `equity_curve.json`,
`drawdown_curve.json`, `manifest.json` match `artifacts.py`'s 15 keys (a superset of
`backtestClient.ts`'s 11 typed fields) + `research_runner.py` consumers. This is the guard that UI + Monte Carlo need zero changes.

### 10.6 Live testnet smoke checklist (manual, integration-marked)

1. `check_clock_sync` passes (drift < 1000ms).
2. `TradingNode` connects (DEMO or explicit URLs), instruments load, factories registered.
3. Warmup bars arrive (`on_start` → `request_bars` → callback).
4. Kill-switch set → node cancels + halts within one bar.
5. `kill -9` the node → restart → reconciliation recovers position, Postgres re-syncs idempotently
   (no duplicate orders/fills), WS events re-emitted.
6. A fill appears in `orders`/`fills`/`positions` and broadcasts on `/ws/market`.
7. URL parity: the node's Binance URLs match the account provisioned.

### 10.7 Crash/reconcile test

`test_nt_live_supervisor.py`: launch a fake node, SIGKILL, assert supervisor marks `failed`, and a
restart re-claims/reconciles using the unique keys (§7.6). Use a mock exec client (no real exchange).

---

## 11. Risks, rollback, and what NOT to touch

### Risks

- **Python 3.12 lock-in**: 2.0rc requires ≥3.13 — out of scope to adopt (§0).
- **Funding/liquidation gaps**: 1.231.0 backtest does not settle funding and (on the low-level
  engine) does not liquidate (§4.4/§4.5). Phase 1 ships without either (`"funding_model": "none"`);
  funding is a gated Phase 1.5 follow-up after the Phase 0 `process(ts_now)` cash-write probe.
  Neither is silently claimed.
- **Fill-timing change**: signal-bar-close vs t+1 (§4.6). Documented and parity-tested, not hidden.
- **Fee/slippage rounding**: small deltas vs legacy Decimal. Accepted.
- **msgspec vs pydantic**: configs are msgspec; use keyword args + `.dict()`.
- **Numpy/numba/scipy resolution**: Nautilus may bump numpy/pandas (§1 resolution gate). Checked
  before code.
- **Sandbox**: Nautilus imports are heavy; suppress the banner, never set `RLIMIT_AS`, measure CPU
  in Phase 0 (§6).
- **Two live paths**: manual REST + Nautilus node must not trade the same account/symbol (§7.8).

### Rollback

- **Phase 1**: `engine` flag is the escape hatch — flip the default back to `"legacy"` with no data
  loss. This is the only flag-rollback window.
- **Phase 2 and later**: legacy backtest code is deleted; rollback is **git revert of the Phase 2
  commit(s)**, not a flag. State this plainly in the Phase 2 commit and don't claim otherwise.
- **Phase 3**: kill the node process; the manual `/api/live/*` REST path + `LiveRiskOpsTab` remain
  functional until deliberately retired.
- Artifacts are immutable files under `data/backtests/{run_id}/`; nothing rewrites old runs.

### What NOT to touch (out of scope, never modify)

- `src/services/demo/` — retired; do not resurrect.
- Manual PaperBroker / OrderPanel (`brokers/paper*.py`, `routes_paper.py`, `order-panel/`) — **and
  `quant_engine/execution/` which is their fill engine**.
- Monte Carlo / Efficient Frontier (`research/*`, `research_runner.py`) — they consume artifact JSON
  + Parquet lake only (only their SELL-only rule is fixed in Phase 1/2, §3.3).
- The Parquet lake schema/reader/writers (`quant_engine/data/*`) and venue constants.
- `mt5_bridge/` and `mt5_adapter.py`.
- Chart/indicator/viewport invariants (`AGENTS.md` §7).

---

## 12. Appendix — verified Nautilus 1.231.0 API reference

Exact imports/signatures confirmed by introspection **and execution** of the installed package:

```python
# Engine
from nautilus_trader.backtest.engine import BacktestEngine          # NOT package root
from nautilus_trader.backtest.config import BacktestEngineConfig    # msgspec struct
from nautilus_trader.config import DataEngineConfig, RiskEngineConfig, ExecEngineConfig, LoggingConfig
# BacktestEngineConfig(environment, trader_id, cache, data_engine, risk_engine, exec_engine, run_analysis, logging, ...)
# BacktestEngine.add_venue(venue, oms_type, account_type, starting_balances, base_currency=None,
#     default_leverage=None, leverages=None, margin_model=None, modules=None, fill_model=None,
#     fee_model=None, latency_model=None, book_type=L1_MBP, routing=False, reject_stop_orders=True,
#     ..., bar_execution=True, bar_adaptive_high_low_ordering=False, trade_execution=True,
#     allow_cash_borrowing=False, frozen_account=False, price_protection_points=None, settlement_prices=None)
#     NOTE: NO liquidation_enabled on add_venue.
# BacktestEngine.add_instrument(instrument)  # must be called AFTER add_venue
# BacktestEngine.add_data(data, client_id=None, validate=True, sort=True)
# BacktestEngine.add_strategy(strategy); BacktestEngine.run(start, end, run_config_id=None, streaming=False)
# BacktestEngine.trader.generate_order_fills_report() -> pd.DataFrame   # PER-ORDER, lacks fill detail

# High-level node (only place liquidation is configurable)
from nautilus_trader.backtest.node import BacktestNode              # BacktestNode(configs: list[BacktestRunConfig])
from nautilus_trader.backtest.config import (BacktestRunConfig, BacktestVenueConfig, BacktestDataConfig)
# BacktestVenueConfig(..., liquidation_enabled=False, liquidation_trigger_ratio=1.0,
#                     liquidation_cancel_open_orders=True, ...)
#   fee_model field needs ImportableFeeModelConfig, book_type is a STRING "L1_MBP"
from nautilus_trader.backtest.config import ImportableFeeModelConfig
# ImportableFeeModelConfig(fee_model_path=..., config_path=..., config={})

# Models (classes in backtest.models; configs in nautilus_trader.config)
from nautilus_trader.backtest.models import (MakerTakerFeeModel, FixedFeeModel, BestPriceFillModel,
    FillModel, LeveragedMarginModel, StandardMarginModel)
# MakerTakerFeeModel(config=None)  — NO maker_rate/taker_rate kwargs; rates from instrument.maker_fee/taker_fee (FRACTIONS)
from nautilus_trader.config import MakerTakerFeeModelConfig   # empty config
# LeveragedMarginModel: init=(notional/leverage)*margin_init; maint=(notional/leverage)*margin_maint
# StandardMarginModel: init=notional*margin_init; maint=notional*margin_maint

# Funding module base (backtest.modules has ONLY FXRolloverInterestModule + these bases)
from nautilus_trader.backtest.modules import SimulationModule, SimulationModuleConfig, FXRolloverInterestModule

# Instruments / data
from nautilus_trader.model.instruments import CryptoPerpetual, Equity, CurrencyPair, FuturesContract
from nautilus_trader.model.data import Bar, BarType, BarSpecification, FundingRateUpdate
# Bar(bar_type, open: Price, high, low, close, volume: Quantity, ts_event, ts_init, is_revision=False)
#   — price & volume precisions MUST match instrument price_precision / size_precision
# BarType.from_str("BTCUSDT-PERP.BINANCE-1-MINUTE-LAST-EXTERNAL")
# BarSpecification(step, aggregation, price_type)
# FundingRateUpdate(instrument_id, rate: Decimal, ts_event, ts_init, interval=None, next_funding_ns=None)
# SimulationModule via add_venue(modules=[...]): ONLY process(ts_now) is called by BacktestEngine
#   (4x per bar). pre_process/on_funding_rate/register_venue/portfolio/exchange exist on the base
#   class but are NEVER invoked by BacktestEngine — do not override them for funding (§4.4).

# Identifiers / objects
from nautilus_trader.model.identifiers import InstrumentId, Symbol, Venue, TraderId, AccountId, ClientId, StrategyId
from nautilus_trader.model.objects import Money, Price, Quantity, Currency
# InstrumentId.from_str("BTCUSDT-PERP.BINANCE"); Currency.from_str("USDT")  (Currency("USDT") is TypeError)
# Money(value, currency).as_decimal(); Price(value, precision); Quantity(value, precision)

# Enums
# AccountType: CASH, MARGIN, BETTING, WALLET
# OmsType: NETTING, HEDGING
# OrderType: MARKET, LIMIT, STOP_MARKET, STOP_LIMIT, ...
# BookType: L1_MBP, L2_MBP, L3_MBO
# PriceType: BID, ASK, MID, LAST, MARK
# BarAggregation: MINUTE, HOUR, DAY, WEEK, ...
# AggregationSource: EXTERNAL, INTERNAL
# TimeInForce: GTC, IOC, FOK, GTD, DAY, ...

# Strategy / orders
from nautilus_trader.trading.strategy import Strategy     # on_start/on_stop/on_bar/on_order_filled/
#   on_position_opened/changed/closed; self.cache, self.clock, self.log, self.portfolio,
#   self.order_factory, self.submit_order, self.submit_order_list, self.request_bars,
#   self.subscribe_bars, self.register_indicator_for_bars, self.cancel_all_orders
#   NOTE: no self.venue attribute; Portfolio.equity(venue=..., account_id=...) -> dict[Currency, Money]
from nautilus_trader.common.factories import OrderFactory
# self.order_factory.market/limit/stop_market/stop_limit/bracket/...
# bracket(..., tp_post_only=True default — pass False for backtest TP execution)
from nautilus_trader.model.events import OrderFilled, PositionOpened
# OrderFilled: last_px, last_qty, commission, order_side, trade_id, position_id, account_id,
#   ts_event, ts_init, liquidity_side, venue_order_id, client_order_id, ...
# PositionOpened: signed_qty, quantity, side, avg_px_open, entry, peak_qty, realized_pnl, ... (NO net_qty)
from nautilus_trader.model.position import Position      # quantity, avg_px_open, realized_pnl, unrealized_pnl, signed_qty, is_long/is_short, venue, symbol

# Live node
from nautilus_trader.live.node import TradingNode        # NOT nautilus_trader.trading.node
# TradingNode(config, loop=None); methods: add_data_client_factory(name, factory), add_exec_client_factory(name, factory),
#   add_stream_processor, build, run/run_async, stop/stop_async, trader, portfolio, cache, ...
#   NO add_strategy / add_instrument_provider. node.trader.add_strategy(strategy)
from nautilus_trader.live.config import TradingNodeConfig  # environment, trader_id, data_engine, risk_engine, exec_engine, data_clients, exec_clients
from nautilus_trader.config import (LiveDataEngineConfig, LiveRiskEngineConfig, LiveExecEngineConfig,
    DatabaseConfig, CacheConfig)
# LiveExecEngineConfig(reconciliation=..., reconciliation_lookback_mins=..., ...)
# LiveRiskEngineConfig(max_notional_per_order: dict[str, int])  — instrument-id string -> int notional
#   (int only, no Decimal/Money) — defense-in-depth per-order cap (§7.3)
# Portfolio.net_position(instrument_id, account_id=None) -> signed Decimal (e.g. Decimal('-1.000'))
# Portfolio.net_exposure(instrument_id) -> UNSIGNED Money — do NOT use as risk exposure input (§7.3)
# CacheConfig(database=DatabaseConfig(type="redis", host=..., port=6379)) — Redis >= 6.2; None = in-memory
# Environment (BACKTEST/SANDBOX/LIVE) lives in nautilus_trader.common.config (NOT nautilus_trader.config)

# Binance adapter
from nautilus_trader.adapters.binance import (BinanceDataClientConfig, BinanceExecClientConfig,
    BinanceInstrumentProviderConfig)
from nautilus_trader.adapters.binance.factories import BinanceLiveDataClientFactory, BinanceLiveExecClientFactory
from nautilus_trader.adapters.binance.config import BinanceAccountType, BinanceEnvironment, BinanceKeyType
# BinanceAccountType: SPOT, MARGIN, ISOLATED_MARGIN, USDT_FUTURES, COIN_FUTURES
# BinanceEnvironment: LIVE, TESTNET, DEMO  (URLs: TESTNET demo-fapi + stream.binancefuture.com;
#   DEMO demo-fapi + demo-fstream; LIVE fapi + fstream)
# BinanceDataClientConfig(api_key, api_secret, account_type, environment, base_url_http, base_url_ws, us,
#   instrument_provider=BinanceInstrumentProviderConfig(load_all=False,
#       load_ids=frozenset({InstrumentId.from_str("BTCUSDT-PERP.BINANCE")})), ...)
#   load_ids MUST be a frozenset — passing a set crashes TradingNode.build() with
#   TypeError: unhashable type: 'set'.
# BinanceExecClientConfig(... + use_reduce_only, futures_leverages, futures_margin_types, ...)

# Analysis (do NOT use for artifacts — §3.2)
from nautilus_trader.analysis.analyzer import PortfolioAnalyzer   # NOT analysis.reporter

# Indicators
from nautilus_trader.indicators import ExponentialMovingAverage

# Adapters present in 1.231.0: binance, bybit, okx, kraken, deribit, dydx, hyperliquid,
#   interactive_brokers (+ interactive_brokers_pyo3, requires 'ibapi'), databento, betfair,
#   polymarket, tardis, bitmex, architect_ax, sandbox. NO alpaca, NO mt5, NO coinbase.
```

---

## 13. Revision log — review rounds 1–3 + alignment round 4 (Antigravity audit)

### Review round 1 (Antigravity audit)

Each line = one finding fixed (what changed):

1. §7.1 TradingNode wiring: factories (`add_data_client_factory`/`add_exec_client_factory`) + `node.trader.add_strategy`; provider config inside `BinanceDataClientConfig`; dict-key casing note; missing-factory no-op warning.
2. §6/§12 BacktestEngine snippet: `add_venue` before `add_instrument`; `Currency.from_str`; `MakerTakerFeeModel()` no-arg (fees from instrument); appendix updated.
3. §4.6/§6/§10: fill timing corrected to signal-bar-close (verified probe: `last_px=102.00`, ts=bar close), SL/TP placed post-fill, `tp_post_only=False`; parity expectations rewritten.
4. §4.4/§4.5/§6/§11: funding + liquidation NOT simulated on 1.231.0 (only `FXRolloverInterestModule`; no `liquidation_enabled` on `add_venue`); custom `SimulationModule` workaround; `BacktestVenueConfig` liquidation noted for the optional BacktestNode path.
5. §4.1/§4.2: `.dt.epoch("ns")` (not `int(row["ts"])`); precision matching (OHLC at price_prec, volume at size_prec); tick/step trailing-zero normalization.
6. §3.2/§5.1: `equity(venue=...)[Currency.from_str(...)].as_decimal()`; `Strategy` has no `self.venue`.
7. §1/§9.2 Phase 2: KEEP `quant_engine/execution/` (PaperBroker's fill engine); repoint `SDK_VERSION`; fix `cli.py`; keep `binance_live.py`/`binance_signing.py` until post-Phase 3; test deletions narrowed.
8. §5.4/§3.1: AST validation skipped for builtin/registry strategies (`is_builtin` in payload); futures sma-only guard moved into legacy branch.
9. §3.3/§10.5: SELL-only closed-trade rule replaced with `is_close` field (`realized_pnl != 0` fallback) in `metrics.py` + `research_runner.py` + parity harness.
10. §7.5/§3.5: new `nt_engine/persistence.py` with direction-aware side/PnL/margin mapping; not the spot-only `paper_*` helpers.
11. §3.2: fills captured from `on_order_filled` (not the per-order `generate_order_fills_report`).
12. §3.3: single canonical `nt_engine/result.py` for `FillRecord`/`EquityPoint`/`BacktestMetrics` (no duplicate definitions). *(Superseded by round 2 #6: canonical `FillRecord` stays in `quant_engine/execution/types.py`; `nt_engine/result.py` holds only `BacktestResult`.)*
13. §7.3: RiskGuard gaps fixed (exposure from `net_exposure` — *(superseded by round 2 #5: use signed `net_position`)*, `bidirectional=True`, unconditional `assert_live_script_allowed`, order-list validation, `RiskEngine` defense-in-depth); `risk_guard.py` listed as edited in Phase 3.
14. §3.4/§7.6: unique index on `orders(account_id, client_order_id)` + `fills.exchange_trade_id` unique column; deterministic ids for idempotent crash recovery.
15. §9.0 Phase 0: explicit data prerequisite (no `binance_futures` data seeded; spike on spot 1m→1h or download futures + register instrument).
16. §7.1: Binance TESTNET/DEMO/LIVE URL mismatch documented; URL parity added to smoke checklist.
17. §11: rollback wording corrected (flag-only in Phase 1; git revert post-Phase 2).
18. §3.6: loopback relay requires `request.client.host` + `secrets.compare_digest` token (not Host/Origin header check).
19. §6: `LoggingConfig(log_level="ERROR")`, no `RLIMIT_AS`, measure CPU in Phase 0.
20. §12: `Environment` in `nautilus_trader.common.config`; `MakerTakerFeeModel()` no-arg; `Currency.from_str`; `BacktestVenueConfig` liquidation fields; `tp_post_only=True`; event field names; fee fractions.
21. §10.5: artifact snapshot asserts the full 14-field `trades.json` contract. *(Superseded by round 2 #3: 15 fields including `is_close`.)*
22. §3.4: `down_revision="0003_phase6_futures_risk_live"`, dropped ORM-only `onupdate`.
23. §8/§9.4: IBKR `ibapi` dependency noted; Phase 4 gated behind a `docs/MULTI_ASSET_DESIGN.md`; base currency no longer hardcoded USDT.
24. §9.1 Phase 1 file list: added `worker/queue.py` (`ClaimedJob.engine`), `worker/supervisor.py`, `routes_backtests.py`, `routes_research.py` SDK_VERSION repoint.
25. §1/§9.0: unverified items listed as explicit Phase 0/3 gates with exact commands (uv resolution, mypy strict, testnet connectivity, ibapi, alembic current, BacktestNode liquidation probe).

### Review round 2 (Antigravity audit)

1. §7.1/§12: `BinanceInstrumentProviderConfig(load_ids=...)` must be a `frozenset({...})` — a `set` crashes `TradingNode.build()` with `TypeError: unhashable type: 'set'`.
2. §1/§9.2 Phase 2: delete `quant_sdk/strategies/sma_crossover.py` with `strategy.py`/`context.py` and repoint `quant_engine/db/importer.py::seed_builtin_scripts` to `nt_engine/strategies/sma_crossover.py`; scope table updated.
3. §3.2/§3.3/§9.1/§10.5: `artifacts.py` edited in Phase 1 to add `"is_close": f.is_close` to `trades_payload` (14→15 keys); snapshot contract now 15 fields.
4. §4.4/§0/§12: verified `BacktestEngine` only calls `SimulationModule.process(ts_now)` (4×/bar), never `pre_process`/`on_funding_rate` — funding uses a preloaded map inside `process()`.
5. §7.3/§12: `net_exposure()` is unsigned `Money`; risk input is signed `net_position(instrument_id) * reference_price` for `bidirectional=True` short limits.
6. §3.3/§9.1: ONE canonical `FillRecord` stays in `quant_engine/execution/types.py` (+ `is_close: bool = False` in Phase 1); `nt_engine/result.py` holds only the minimal `BacktestResult` DTO; `EquityPoint`/`BacktestMetrics` stay in `metrics.py`; no `nt_engine.result.FillRecord`.
7. §1/§3.3/§9.1: `worker/research_runner.py` added to Phase 1 files-to-modify with the exact `is_close` / `realized_pnl != 0` fallback filter.
8. §4.2: `margin_init=Decimal("1")` comment corrected — it linearly scales `LeveragedMarginModel` initial margin `(notional/leverage)*margin_init` (not a placeholder).
9. Funding decision made consistent (§0/§4.4/§4.6/§6/§10.3/§11/Open decisions): **Phase 1 ships without funding simulation**; `FundingModule` is a gated **Phase 1.5** follow-up (new Phase 1.5 section) after the Phase 0 `process(ts_now)` cash-write probe; fallback = offline accrual or documented gap; `"funding_model"` recorded in `manifest.json`.
10. §6: `margin_model=LeveragedMarginModel()` / `default_leverage=...` now conditional on `is_futures` (`None` for `AccountType.CASH`).
11. §7.3/§12: `LiveRiskEngineConfig(max_notional_per_order=...)` documented as `dict[str, int]` (instrument-id string → int notional), with example.
12. Phase 0 gate 6 + Phase 2 gate: migration 0004 partial unique index requires Postgres 16 (a few data/CSV tests use SQLite; do not run 0004 on SQLite).

### Review round 3 (Antigravity audit)

1. §3.3/§9.1/§1: `artifacts.save_backtest_artifacts` takes a structural `BacktestResultLike` Protocol, so both the legacy `BacktestResult` and `nt_engine.result.BacktestResult` type-check during the Phase 1 parity window — no concrete-class repoint in Phase 1.
2. §1/§3.4/§9.1: ORM models edited in Phase 1 with migration 0004 — `BacktestRunRow.engine` + `LiveStrategyRunRow` (`models.py`), `FillRow.exchange_trade_id` + partial unique indexes (`models_trading.py`) — because `tests/conftest.py` builds schema via `Base.metadata.create_all`.
3. §9.2 Phase 2: `api/routes_scripts.py` + `PythonScriptModal.tsx` + `tests/e2e/api-mode.spec.ts` updated for builtin Nautilus scripts (`Validate AST` skip / read-only) so the `Python Scripts → Validate AST` e2e doesn't break.
4. §7.1: fixed missing `)` in the `BinanceDataClientConfig(...)` snippet.
5. Header bumped to revision 3; §1 execution row corrected to `KEEP (1-line edit to types.py)`; §10.5 clarified that the 15-field `trades.json` is a superset of `backtestClient.ts`'s 11 typed fields.

### Alignment round 4 (long-term sustainability)

1. Added **§14 Long-term alignment** — what becomes Nautilus-only (strategy interface, exchange connectivity, fills/accounting) vs what stays ours (data lake, metrics/artifacts, research, safety/universe, PaperBroker) + post-cutover cleanup backlog.
2. Added **§9 Phase 3.5** — post-live cleanup PR deleting the manual Binance REST path (`binance_live.py`, `binance_signing.py`, manual `/api/live/orders` + `/api/live/reconcile`), keeping kill-all / risk-config / credentials.
3. §1 scope row, §7.3 clock-sync note, §7.8 and Open decision 11 now point at Phase 3.5; header bumped to revision 4.

## 14. Long-term alignment — what becomes Nautilus-only, what stays ours

Rule: **buy the engine, own your data and your tools.** Nautilus owns matching, orders, fills,
positions, accounting and broker connectivity. Project Quant keeps the data lake, the UI,
Postgres, metrics artifacts, research tools, safety rules and risk policy. Do not move the second
group onto Nautilus; do not keep extending the first group.

| Area | Decision | Notes |
| :--- | :--- | :--- |
| Strategy interface | **Nautilus-only going forward** | New strategies are `nt_engine/strategies/*` Nautilus `Strategy` subclasses. `quant_sdk/{strategy,context,strategies}` are deleted in Phase 2. Vectorized `generate_signals(df)` stays **backtest-only** via `SignalReplayStrategy` — no new features, no live support. If you ever want user-authored live strategies, ship an event-driven Nautilus template, not the old SDK. |
| Fill engine / PaperBroker | **Frozen; optional revisit** | `quant_engine/execution/*` + `brokers/paper*.py` serve manual UI paper trading only. No new order types/features beyond critical fixes. Optional Phase 5 spike "PaperBroker on Nautilus simulated venue" only if manual/backend divergence becomes a real problem. |
| Data lake | **Keep format; align the contract** | Parquet + Polars stay the source of truth (ingestion, cleaning, resampling, sessions, corporate actions). The adapter contract is what must be exact: bar-open vs bar-close timestamps, tick/step precision, venue + InstrumentId naming, perp extra files. Optional later: `nt_engine/catalog.py` export to a Nautilus ParquetDataCatalog (cache for `BacktestNode` only, never source of truth). |
| Metrics / artifact JSON | **Keep, harden** | Keep `metrics.py` + `trades.json` / `equity_curve.json` / `metrics.json` as the UI + Monte Carlo contract; never replace the numbers with Nautilus `PortfolioAnalyzer` output. Existing bug fixes stay (`is_close`). Annualization is currently √365 (crypto); when Phase 4 adds equities/FX, add a venue→factor map (`binance_*` 365, US equities 252, FX 260) in `metrics.py`. Nautilus account reports are a parity oracle in tests only. |
| Research (Monte Carlo, Efficient Frontier) | **Stay separate, never migrate** | They consume artifact JSON + the lake; Nautilus does not do trade reshuffle or efficient frontier. Only change: `research_runner.py` `is_close` filter (Phase 1). |
| Safety / universe | **Keep** | `quant_sdk/safety.py` AST allowlist stays; the vectorized prefix canary (`verify_vectorized_prefix_canary`) is **extracted out of `causality.py` into `quant_sdk/canary.py` in Phase 2 before `causality.py` is deleted** (it guards custom vectorized scripts against lookahead); `backtest/universe.py` + snapshots stay (survivorship is a data issue). The rest of `causality.py` (engine-specific) is deleted — Nautilus's closed-bar delivery is the causal guarantee. |
| Manual Binance REST live path | **Delete after proof** | Phase 3.5 deletes `binance_live.py`, `binance_signing.py`, manual `/api/live/orders` + `/api/live/reconcile`, and rewires the survivors (§9 Phase 3.5): `kill-all` flips the DB kill switch + signals the node (no REST cancel), `clock-check` is removed, `GET /api/live/orders` either inlines `to_reconciliation_dict` or retires. All exchange traffic goes through Nautilus adapters. Keep kill-all / risk-config / credentials. |
| Nautilus version policy | **Pin, upgrade deliberately** | `nautilus_trader==1.231.0` exact pin in `pyproject.toml` + `uv.lock`; never a `>=` range. Upgrades = dedicated PR running the parity harness + DEMO smoke. Re-evaluate 2.0 GA only after a separate backend Python 3.13+ migration. |

### Post-cutover cleanup backlog (do not bundle into Phases 1–3)

1. **Phase 2**: delete the legacy strategy SDK (already planned) — after this, `quant_sdk/` holds `__init__.py`, `safety.py`, and `canary.py` (the extracted prefix canary).
2. **Phase 3.5**: delete the manual Binance REST path (§9 Phase 3.5).
3. **Phase 4 (after `docs/MULTI_ASSET_DESIGN.md`)**: per-venue annualization in `metrics.py`; per-venue base currency; IBKR `ibapi`.
4. **Optional, only if the need shows up**: Nautilus ParquetDataCatalog export; PaperBroker on the Nautilus simulated venue.

### Review round 4 (Antigravity audit — post-alignment)

1. §1/§9.2/§14: `verify_vectorized_prefix_canary` (lives in `causality.py:139`, entangled with legacy `engine`/`quant_sdk` imports) must be extracted into new `quant_sdk/canary.py` (stdlib + polars only) with `job_runner.py` + `backtest/__init__.py` repointed **before** `causality.py` is deleted.
2. §9 Phase 3.5/§14: surviving `/api/live/*` routes rewired to drop `binance_live`/`binance_signing` imports — `POST /api/live/kill-all` flips the DB kill switch + signals the live node and returns a new fixed contract `{"kill_switch_active", "node_notified", "local_records_canceled"}`; `/api/live/clock-check` removed (or tiny httpx `/time` reimpl); `GET /api/live/orders` inlines/moves `to_reconciliation_dict` or retires; kill-all tests updated.
3. §14: `quant_sdk/` after Phase 2 = `__init__.py` + `safety.py` + `canary.py`.
4. §3.4/§9.2: ORM partial unique `Index` must pass both `postgresql_where=` and `sqlite_where=`; verify on the SQLite `create_all` tests (`test_phase2_data_sources.py`, `test_csv_import_and_inventory.py`).

### Review round 5 (Antigravity audit — consistency nits)

1. §1 scope table: removed `binance_signing` from the `KEEP (small edits)` row (it is listed once under `KEEP until Phase 3.5 cleanup`).
2. §3.5: legacy `/api/live/*` routes now marked "unchanged in Phase 3; rewired/removed in Phase 3.5 (§9 Phase 3.5)".

---

## Open decisions (with recommendation)

1. **Version pin** — *Recommendation*: `nautilus_trader==1.231.0` (the **only** option: 2.0rc12
   requires Python ≥3.13,<3.16; repo pins 3.12). Non-negotiable unless the backend is also migrated
   to 3.13 — out of scope. Consequence: funding + liquidation are NOT natively simulated (§4.4/§4.5);
   Phase 1 ships without either, funding is a gated Phase 1.5 follow-up.
2. **Runner API** — *Recommendation*: low-level `BacktestEngine` for Phase 1 (no liquidation, no
   funding). *Alternative*: `BacktestNode` + `BacktestVenueConfig(liquidation_enabled=True)` gives
   liquidation but needs catalog-based data + importable configs — schedule as Phase 1.5 only if
   liquidation parity is demanded.
3. **Strategy contract** — *Recommendation*: custom scripts vectorized/backtest-only via
   `SignalReplayStrategy`; live = event-driven built-in Nautilus `Strategy` only.
4. **Paper broker scope** — *Recommendation*: leave manual PaperBroker/OrderPanel **and
   `quant_engine/execution/`** untouched.
5. **First live venue** — *Recommendation*: Binance USD-M **DEMO/testnet** first (with URL parity
   smoke check).
6. **Live state store** — *Recommendation*: in-memory cache + native reconciliation in Phase 3;
   Redis optional later.
7. **Live fills reuse existing tables** — *Recommendation*: yes, reuse `orders`/`fills`/`positions`/
   `ledger_entries`/`accounts` with a dedicated live `account_id` + direction-aware mappers + the
   0004 unique-key migration.
8. **Slippage** — *Recommendation*: parity harness at `slippage_bps=0`; add `BpsSlippageFillModel`
   later.
9. **Funding modeling** — *Recommendation*: Phase 1 ships without funding (`"funding_model":
   "none"`); a gated Phase 1.5 `SimulationModule.process(ts_now)` `FundingModule` (preloaded map)
   only if the Phase 0 account-cash-write probe passes, else offline accrual. Record `funding_model`
   in `manifest`.
10. **Liquidation parity** — *Recommendation*: not simulated in v1; optional BacktestNode follow-up.
11. **Manual REST live path** — *Recommendation*: keep through Phase 3, delete in **Phase 3.5**
    cleanup after the node is proven (§9 Phase 3.5).
