import type { SeriesMarker, Time } from "lightweight-charts";
import type { BacktestTradeDto } from "../../../../services/api/backtestClient.ts";
import type { PreviewCandleDto } from "../../../../services/api/dataClient.ts";
import type { ChartColors } from "../../constants.ts";

export const WORKER_RUN_TIMEOUT_SEC = 120;
export const MIN_TOP_HEIGHT_PX = 220;
export const MIN_BOTTOM_HEIGHT_PX = 180;
export const DEFAULT_SPLIT_RATIO = 0.52;

/** Convert epoch milliseconds (inventory/coverage API) to UTC YYYY-MM-DD. */
export function msToUtcDate(tsMs: number): string {
  return new Date(tsMs).toISOString().slice(0, 10);
}

/** Convert a UTC YYYY-MM-DD end date to epoch seconds (inclusive end of day for /data/preview). */
export function dateToUtcEndSec(dateStr: string): number | undefined {
  const ms = Date.parse(`${dateStr}T23:59:59Z`);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : undefined;
}

/** Convert a trade ISO timestamp to epoch seconds. */
export function tradeTimeToSec(iso: string): number | null {
  const ms = Date.parse(iso);
  return Number.isFinite(ms) ? Math.floor(ms / 1000) : null;
}

/** Precision-aware price formatting so FX and sub-cent crypto don't collapse to 2 decimals. */
export function formatTradePrice(raw: string | number): string {
  if (typeof raw === "string" && raw.trim() === "") return "—";
  const n = typeof raw === "number" ? raw : Number(raw);
  if (!Number.isFinite(n)) return String(raw);
  const abs = Math.abs(n);
  if (abs === 0) return "0.00";
  if (abs >= 100) return n.toFixed(2);
  if (abs >= 1) return n.toFixed(4);
  if (abs >= 0.001) return n.toFixed(6);
  return n.toFixed(8);
}

/** Binary search for the last loaded bar whose open time <= targetSec. */
function findBarAtOrBefore(bars: readonly PreviewCandleDto[], targetSec: number): number | null {
  let lo = 0;
  let hi = bars.length - 1;
  let found = -1;
  while (lo <= hi) {
    const mid = (lo + hi) >> 1;
    const t = bars[mid]!.time;
    if (t <= targetSec) {
      found = mid;
      lo = mid + 1;
    } else {
      hi = mid - 1;
    }
  }
  return found >= 0 ? bars[found]!.time : null;
}

/**
 * Snap BacktestTradeDto fills (ISO string timestamps, decimal strings) onto loaded
 * open-timestamped preview candles (epoch seconds), omitting out-of-window trades
 * and sorting ascending as required by Lightweight Charts setMarkers().
 * When `!hasNewer` and `intervalSec` is provided, fills inside the final loaded bar
 * `[maxBarSec, maxBarSec + intervalSec)` snap onto that final bar.
 */
export function snapTradesToBars(
  trades: readonly BacktestTradeDto[],
  bars: readonly PreviewCandleDto[],
  colors: Pick<ChartColors, "up" | "down">,
  opts?: { intervalSec?: number; hasNewer?: boolean },
): SeriesMarker<Time>[] {
  if (trades.length === 0 || bars.length === 0) return [];
  const minBarSec = bars[0]!.time;
  const maxBarSec = bars[bars.length - 1]!.time;
  const upperBound =
    !opts?.hasNewer && opts?.intervalSec && opts.intervalSec > 0
      ? maxBarSec + opts.intervalSec - 1
      : maxBarSec;

  const snapped: Array<{ time: number; fillId: number; marker: SeriesMarker<Time> }> = [];
  for (const t of trades) {
    const fillSec = tradeTimeToSec(t.time);
    if (fillSec === null || fillSec < minBarSec || fillSec > upperBound) continue;
    const barTime = findBarAtOrBefore(bars, fillSec);
    if (barTime === null) continue;
    const isBuy = t.side === "BUY";
    const priceLabel = formatTradePrice(t.fill_price);
    const roleTag = t.is_close ? " (close)" : "";
    snapped.push({
      time: barTime,
      fillId: t.fill_id,
      marker: {
        time: barTime as Time,
        position: isBuy ? "belowBar" : "aboveBar",
        color: isBuy ? colors.up : colors.down,
        shape: isBuy ? "arrowUp" : "arrowDown",
        text: `${t.side}${roleTag} @ ${priceLabel}`,
      },
    });
  }

  snapped.sort((a, b) => a.time - b.time || a.fillId - b.fillId);
  return snapped.map((item) => item.marker);
}

/** Clamp top-half split ratio against container height and min pane sizes. */
export function clampSplitRatio(ratio: number, containerHeight: number): number {
  const safeRatio = Number.isFinite(ratio) ? ratio : DEFAULT_SPLIT_RATIO;
  if (!Number.isFinite(containerHeight) || containerHeight <= 0) {
    return Math.min(0.8, Math.max(0.25, safeRatio));
  }
  const minRatio = Math.min(0.45, MIN_TOP_HEIGHT_PX / containerHeight);
  const maxRatio = Math.max(0.55, 1 - MIN_BOTTOM_HEIGHT_PX / containerHeight);
  return Math.min(maxRatio, Math.max(minRatio, safeRatio));
}

/** Known default JSON params for built-in scripts (sma_crossover uses Simple UI). */
export function defaultParamsJsonForScript(scriptId: string): string {
  if (scriptId === "ema_cross_4") {
    return JSON.stringify({ ema1: 8, ema2: 13, ema3: 21, ema4: 55, pct_cash: "1.0" }, null, 2);
  }
  return JSON.stringify({ fast: 10, slow: 20 }, null, 2);
}

/** Parse and validate a JSON params object string. */
export function parseParamsJson(
  raw: string,
): { ok: true; value: Record<string, unknown> } | { ok: false; error: string } {
  const trimmed = raw.trim();
  if (!trimmed) return { ok: true, value: {} };
  try {
    const parsed: unknown = JSON.parse(trimmed);
    if (!parsed || typeof parsed !== "object" || Array.isArray(parsed)) {
      return { ok: false, error: "Params must be a JSON object (e.g. {\"fast\": 10})." };
    }
    return { ok: true, value: parsed as Record<string, unknown> };
  } catch (err) {
    return {
      ok: false,
      error: err instanceof Error ? `Invalid JSON: ${err.message}` : "Invalid JSON params",
    };
  }
}

/** Convert an interval string (e.g. "15m", "4h", "1d") to seconds for jump-to-trade padding. */
export function intervalToSeconds(interval: string): number {
  const m = /^(\d+)([mhdw])$/.exec(interval);
  if (!m) return 3600;
  const n = Number(m[1]);
  const unit = m[2];
  if (unit === "m") return n * 60;
  if (unit === "h") return n * 3600;
  if (unit === "d") return n * 86_400;
  if (unit === "w") return n * 604_800;
  return 3600;
}
