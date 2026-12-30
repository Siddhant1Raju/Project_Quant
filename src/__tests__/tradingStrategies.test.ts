import { describe, expect, it } from "vitest";
import {
  clampSplitRatio,
  dateToUtcEndSec,
  defaultParamsJsonForScript,
  formatTradePrice,
  intervalToSeconds,
  msToUtcDate,
  parseParamsJson,
  snapTradesToBars,
  tradeTimeToSec,
} from "../pages/trading/backtester/trading-strategies/strategyHelpers.ts";
import { tokenizePython } from "../pages/trading/backtester/trading-strategies/pythonTokenizer.ts";
import type { BacktestTradeDto } from "../services/api/backtestClient.ts";
import type { PreviewCandleDto } from "../services/api/dataClient.ts";

const bars: PreviewCandleDto[] = [
  { time: 1_700_000_000, open: 100, high: 105, low: 99, close: 104, volume: 10 },
  { time: 1_700_003_600, open: 104, high: 108, low: 103, close: 107, volume: 12 },
  { time: 1_700_007_200, open: 107, high: 110, low: 106, close: 109, volume: 15 },
];

const mkTrade = (overrides: Partial<BacktestTradeDto>): BacktestTradeDto => ({
  fill_id: 1,
  venue_symbol: "BTCUSDT",
  side: "BUY",
  source: "bar_open",
  time: new Date(1_700_000_000 * 1000).toISOString(),
  raw_price: "100",
  fill_price: "100.5",
  qty: "1",
  notional: "100.5",
  fee: "0.1",
  realized_pnl: "0",
  is_close: false,
  ...overrides,
});

const colors = { up: "#0ecb81", down: "#f6465d" };

describe("strategyHelpers", () => {
  it("converts ms/sec helpers accurately", () => {
    expect(msToUtcDate(Date.UTC(2025, 0, 15, 12, 30))).toBe("2025-01-15");
    expect(dateToUtcEndSec("2025-01-15")).toBe(Date.UTC(2025, 0, 15, 23, 59, 59) / 1000);
    expect(tradeTimeToSec("2025-01-15T01:00:00Z")).toBe(Date.UTC(2025, 0, 15, 1, 0, 0) / 1000);
    expect(tradeTimeToSec("invalid")).toBeNull();
    expect(intervalToSeconds("15m")).toBe(900);
    expect(intervalToSeconds("4h")).toBe(14_400);
    expect(intervalToSeconds("1d")).toBe(86_400);
  });

  it("snaps open, intrabar, and out-of-window trades cleanly and sorts ascending", () => {
    const trades: BacktestTradeDto[] = [
      // Intrabar close on bar 2 (between bar 2 and bar 3)
      mkTrade({
        fill_id: 3,
        side: "SELL",
        is_close: true,
        fill_price: "108.25",
        time: new Date((1_700_003_600 + 1800) * 1000).toISOString(),
      }),
      // Out of window (before first bar)
      mkTrade({
        fill_id: 1,
        time: new Date((1_700_000_000 - 3600) * 1000).toISOString(),
      }),
      // Exact open match on bar 1
      mkTrade({
        fill_id: 2,
        side: "BUY",
        is_close: false,
        fill_price: "101",
        time: new Date(1_700_000_000 * 1000).toISOString(),
      }),
      // Out of window (after last bar even with intervalSec margin)
      mkTrade({
        fill_id: 4,
        time: new Date((1_700_007_200 + 3600) * 1000).toISOString(),
      }),
    ];

    const markers = snapTradesToBars(trades, bars, colors, { intervalSec: 3600, hasNewer: false });
    expect(markers).toHaveLength(2);
    expect(markers[0]).toMatchObject({
      time: 1_700_000_000,
      position: "belowBar",
      shape: "arrowUp",
      color: colors.up,
      text: "BUY @ 101.00",
    });
    expect(markers[1]).toMatchObject({
      time: 1_700_003_600,
      position: "aboveBar",
      shape: "arrowDown",
      color: colors.down,
      text: "SELL (close) @ 108.25",
    });

    // Intrabar fill inside the final loaded bar snaps when !hasNewer, omitted when hasNewer=true
    const lastBarFill = [
      mkTrade({
        fill_id: 5,
        side: "SELL",
        is_close: true,
        fill_price: "1.0842",
        time: new Date((1_700_007_200 + 1800) * 1000).toISOString(),
      }),
    ];
    const snappedEnd = snapTradesToBars(lastBarFill, bars, colors, { intervalSec: 3600, hasNewer: false });
    expect(snappedEnd).toHaveLength(1);
    expect(snappedEnd[0]?.text).toBe("SELL (close) @ 1.0842");
    expect(snapTradesToBars(lastBarFill, bars, colors, { intervalSec: 3600, hasNewer: true })).toHaveLength(0);
  });

  it("handles default params and validates JSON object params", () => {
    const ema = parseParamsJson(defaultParamsJsonForScript("ema_cross_4"));
    expect(ema.ok).toBe(true);
    if (ema.ok) expect(ema.value).toMatchObject({ ema1: 8, ema4: 55, pct_cash: "1.0" });
    expect(parseParamsJson("[1,2,3]").ok).toBe(false);
    expect(parseParamsJson("{bad").ok).toBe(false);
    expect(parseParamsJson("  ").ok).toBe(true);
  });

  it("clamps split ratios within min pane bounds", () => {
    expect(clampSplitRatio(0.05, 800)).toBeGreaterThanOrEqual(0.25);
    expect(clampSplitRatio(0.95, 800)).toBeLessThanOrEqual(0.78);
    expect(clampSplitRatio(Number.NaN, 800)).toBeCloseTo(0.52);
  });

  it("formats trade prices across equities, FX, sub-cent crypto, and empty strings", () => {
    expect(formatTradePrice("")).toBe("—");
    expect(formatTradePrice("   ")).toBe("—");
    expect(formatTradePrice("94120.5")).toBe("94120.50");
    expect(formatTradePrice("1.0842")).toBe("1.0842");
    expect(formatTradePrice("0.045123")).toBe("0.045123");
    expect(formatTradePrice("0.00000032")).toBe("0.00000032");
  });

  it("tokenizes Python keywords, defs/calls, strings, numbers, comments, and self", () => {
    const sample = `def generate_signals(df, params):\n    # sma\n    fast = int(params.get("fast", 10))\n    return self`;
    const tokens = tokenizePython(sample);
    const pick = (text: string) => tokens.find((t) => t.text === text)?.kind;
    expect(pick("def")).toBe("keyword");
    expect(pick("generate_signals")).toBe("fn");
    expect(pick("# sma")).toBe("comment");
    expect(pick("int")).toBe("fn");
    expect(pick("get")).toBe("fn");
    expect(pick('"fast"')).toBe("string");
    expect(pick("10")).toBe("number");
    expect(pick("self")).toBe("self");
    expect(tokens.map((t) => t.text).join("")).toBe(sample);
  });
});
