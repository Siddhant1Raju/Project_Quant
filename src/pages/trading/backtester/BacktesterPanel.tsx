import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import {
  backtestApi,
  type BacktestArtifactsDto,
  type BacktestRunDto,
  type VettedScript,
} from "../../../services/api/backtestClient.ts";
import { dataApi } from "../../../services/api/dataClient.ts";
import { queryKeys } from "../../../services/queries/keys.ts";
import { toast } from "../../../services/toast.ts";
import { BacktesterSidebar, type BacktesterSubTab } from "./BacktesterSidebar.tsx";
import { BacktestResultsView } from "./BacktestResultsView.tsx";
import { CoverageBar } from "./CoverageBar.tsx";
import { LiveRiskOpsTab } from "./LiveRiskOpsTab.tsx";
import { MultiAssetBridgeTab } from "./MultiAssetBridgeTab.tsx";
import { PortfolioFrontierPanel } from "./PortfolioFrontierPanel.tsx";
import { StrategyRunForm } from "./StrategyRunForm.tsx";
import { TradingStrategiesTab } from "./trading-strategies/TradingStrategiesTab.tsx";
import type { ChartBacktestOverlay } from "./types.ts";
import { makeQueuedRunStub, useBacktestPoll } from "./useBacktestPoll.ts";

interface BacktesterPanelProps {
  selectedSymbol: string;
  onSelectSymbol?: (symbol: string) => void;
  timeframe: string;
  onOverlayChange?: (overlay: ChartBacktestOverlay | null) => void;
}

export function BacktesterPanel({
  selectedSymbol,
  onSelectSymbol,
  timeframe,
  onOverlayChange,
}: BacktesterPanelProps) {
  const [scripts, setScripts] = useState<VettedScript[]>([]);
  const [scriptId, setScriptId] = useState("sma_crossover");
  const [interval, setIntervalVal] = useState(timeframe || "1h");
  const [startDate, setStartDate] = useState("2025-01-01");
  const [endDate, setEndDate] = useState("2025-03-31");
  const [fast, setFast] = useState("10");
  const [slow, setSlow] = useState("20");
  const [activeRun, setActiveRun] = useState<BacktestRunDto | null>(null);
  const [artifacts, setArtifacts] = useState<BacktestArtifactsDto | null>(null);
  const [showOnChart, setShowOnChart] = useState(true);
  const [submitting, setSubmitting] = useState(false);
  const [subTab, setSubTab] = useState<BacktesterSubTab>("strategy");
  const [hasVisitedStrategies, setHasVisitedStrategies] = useState(false);
  const [selectedItemKey, setSelectedItemKey] = useState("");
  const latestRunIdRef = useRef<string | null>(null);
  const submittedSymbolRef = useRef(selectedSymbol);

  const handleTabChange = (next: BacktesterSubTab) => {
    if (next === "strategies") setHasVisitedStrategies(true);
    setSubTab(next);
  };

  const { data: inventory, isLoading: inventoryLoading, isError: inventoryError } = useQuery({
    queryKey: queryKeys.data.inventory(),
    queryFn: () => dataApi.getInventory(),
    staleTime: 15_000,
  });

  const inventoryItems = useMemo(
    () => (inventory?.items ?? []).filter((item) => item.total_bars > 0),
    [inventory],
  );
  const duplicateSymbols = useMemo(() => {
    const counts = new Map<string, number>();
    for (const it of inventoryItems) counts.set(it.display_symbol, (counts.get(it.display_symbol) ?? 0) + 1);
    return new Set([...counts.entries()].filter(([, n]) => n > 1).map(([sym]) => sym));
  }, [inventoryItems]);

  const selectedVenueItem = useMemo(
    () =>
      inventoryItems.find((i) => i.key === selectedItemKey && i.display_symbol === selectedSymbol) ??
      inventoryItems.find((i) => i.display_symbol === selectedSymbol) ??
      null,
    [inventoryItems, selectedItemKey, selectedSymbol],
  );

  const pickerPlaceholder = inventoryLoading
    ? "Loading…"
    : inventoryError
      ? "Failed to load"
      : inventoryItems.length === 0
        ? "No local data"
        : "Select instrument";

  useEffect(() => {
    let active = true;
    void backtestApi
      .listScripts()
      .then((list) => {
        if (!active) return;
        setScripts((prev) => (prev.length > 0 ? prev : list));
        if (list.length > 0) setScriptId((prev) => (list.some((s) => s.id === prev) ? prev : list[0]!.id));
      })
      .catch((err) => {
        if (active) toast.error("Failed to Load Scripts", err instanceof Error ? err.message : "Error");
      });
    return () => {
      active = false;
    };
  }, []);

  const { isActive: isRunning } = useBacktestPoll(activeRun, {
    onUpdate: (next) => {
      if (latestRunIdRef.current === next.run_id) setActiveRun(next);
    },
    onSucceeded: (next) => {
      const runSym = submittedSymbolRef.current;
      void backtestApi
        .getArtifacts(next.run_id)
        .then((art) => {
          if (latestRunIdRef.current !== next.run_id) return;
          setArtifacts(art);
          if (showOnChart) onOverlayChange?.({ symbol: runSym, trades: art.trades });
        })
        .catch((err) => {
          if (latestRunIdRef.current === next.run_id) {
            toast.error("Failed to Load Artifacts", err instanceof Error ? err.message : "Error");
          }
        });
    },
    onFailed: (next) => {
      if (latestRunIdRef.current === next.run_id) toast.error("Backtest Failed", next.error ?? "Execution error");
    },
  });

  const handleRun = async () => {
    if (submitting || isRunning) return;
    setSubmitting(true);
    try {
      const { run_id } = await backtestApi.submit({
        symbols: [selectedSymbol],
        venue: selectedVenueItem?.venue,
        interval,
        start: `${startDate}T00:00:00Z`,
        end: `${endDate}T23:59:59Z`,
        script_id: scriptId,
        params: { fast: Number(fast) || 10, slow: Number(slow) || 20 },
      });
      latestRunIdRef.current = run_id;
      submittedSymbolRef.current = selectedSymbol;
      setArtifacts(null);
      setActiveRun(makeQueuedRunStub({ run_id, script_id: scriptId, instrument_ids: [selectedSymbol], interval }));
      void backtestApi.getRun(run_id).then((r) => {
        if (latestRunIdRef.current === run_id) setActiveRun(r);
      }).catch(() => {});
    } catch (err) {
      toast.error("Backtest Submit Failed", err instanceof Error ? err.message : "Error");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancel = async () => {
    if (!activeRun) return;
    const cancelId = activeRun.run_id;
    try {
      await backtestApi.cancelRun(cancelId);
      const updated = await backtestApi.getRun(cancelId);
      if (latestRunIdRef.current === cancelId) setActiveRun(updated);
    } catch (err) {
      toast.error("Cancel Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const toggleMarkers = () => {
    const next = !showOnChart;
    setShowOnChart(next);
    onOverlayChange?.(next && artifacts ? { symbol: submittedSymbolRef.current, trades: artifacts.trades } : null);
  };

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden text-xs md:flex-row" data-testid="backtester-panel">
      <BacktesterSidebar value={subTab} onChange={handleTabChange} />

      <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden">
        {hasVisitedStrategies && (
          <div className={subTab === "strategies" ? "flex h-full flex-col p-3" : "hidden"}>
            <TradingStrategiesTab
              initialSymbol={selectedSymbol}
              timeframe={timeframe}
              scripts={scripts}
              inventoryItems={inventoryItems}
              inventoryLoading={inventoryLoading}
              inventoryError={inventoryError}
              onScriptSaved={(saved) =>
                setScripts((prev) =>
                  [...prev.filter((s) => s.id !== saved.id), saved].sort((a, b) => a.name.localeCompare(b.name)),
                )
              }
              onScriptDeleted={(deletedId) => {
                setScripts((prev) => prev.filter((s) => s.id !== deletedId));
                setScriptId((prev) => (prev === deletedId ? "sma_crossover" : prev));
              }}
            />
          </div>
        )}

        <div className={subTab === "strategies" ? "hidden" : "h-full overflow-auto p-4 space-y-3"}>
          {subTab === "frontier" ? (
            <PortfolioFrontierPanel />
          ) : subTab === "live" ? (
            <LiveRiskOpsTab selectedSymbol={selectedSymbol} />
          ) : subTab === "multi_asset" ? (
            <MultiAssetBridgeTab selectedSymbol={selectedSymbol} />
          ) : (
            <>
              <div className="space-y-2">
                <h2 className="text-sm font-semibold text-foreground">Monte Carlo Simulation</h2>
                <div className="flex items-center gap-2">
                  <Label htmlFor="backtest-instrument-select" className="text-xs font-normal normal-case">
                    Select instrument:
                  </Label>
                  <Select
                    value={selectedVenueItem?.key ?? ""}
                    onValueChange={(key) => {
                      setSelectedItemKey(key);
                      const it = inventoryItems.find((x) => x.key === key);
                      if (it) onSelectSymbol?.(it.display_symbol);
                    }}
                    disabled={inventoryItems.length === 0}
                  >
                    <SelectTrigger
                      id="backtest-instrument-select"
                      aria-label="Backtest instrument"
                      data-testid="backtest-instrument-select"
                      className="w-48 bg-secondary font-mono"
                    >
                      <SelectValue placeholder={pickerPlaceholder} />
                    </SelectTrigger>
                    <SelectContent>
                      {inventoryItems.map((it) => (
                        <SelectItem key={it.key} value={it.key} className="font-mono">
                          {duplicateSymbols.has(it.display_symbol)
                            ? `${it.display_symbol} · ${it.source_label}`
                            : it.display_symbol}
                        </SelectItem>
                      ))}
                    </SelectContent>
                  </Select>
                </div>
              </div>

              <CoverageBar
                symbol={selectedVenueItem?.venue_symbol ?? selectedSymbol}
                venue={selectedVenueItem?.venue}
                interval={interval}
                startDate={startDate}
                endDate={endDate}
              />
              <StrategyRunForm
                selectedSymbol={selectedSymbol}
                scripts={scripts}
                scriptId={scriptId}
                setScriptId={setScriptId}
                interval={interval}
                setIntervalVal={setIntervalVal}
                startDate={startDate}
                setStartDate={setStartDate}
                endDate={endDate}
                setEndDate={setEndDate}
                fast={fast}
                setFast={setFast}
                slow={slow}
                setSlow={setSlow}
                isRunning={isRunning}
                submitting={submitting}
                artifacts={artifacts}
                showOnChart={showOnChart}
                onRun={handleRun}
                onCancel={handleCancel}
                onToggleMarkers={toggleMarkers}
              />

              {activeRun && (
                <div className="text-xs text-muted-foreground font-mono">
                  Run {activeRun.run_id.slice(0, 8)} — status:{" "}
                  <span className="text-foreground font-semibold">{activeRun.status}</span>
                  {activeRun.error ? ` (${activeRun.error})` : ""}
                </div>
              )}

              {artifacts && <BacktestResultsView artifacts={artifacts} />}
            </>
          )}
        </div>
      </div>
    </div>
  );
}
