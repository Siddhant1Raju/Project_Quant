import { useQuery } from "@tanstack/react-query";
import { useEffect, useMemo, useState } from "react";
import { Globe, PieChart, ShieldAlert, TrendingUp } from "lucide-react";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";
import {
  backtestApi,
  type BacktestArtifactsDto,
  type BacktestRunDto,
  type VettedScript,
} from "../../../services/api/backtestClient.ts";
import { dataApi } from "../../../services/api/dataClient.ts";
import { queryKeys } from "../../../services/queries/keys.ts";
import { toast } from "../../../services/toast.ts";
import { BacktestResultsView } from "./BacktestResultsView.tsx";
import { LiveRiskOpsTab } from "./LiveRiskOpsTab.tsx";
import { MultiAssetBridgeTab } from "./MultiAssetBridgeTab.tsx";
import { PortfolioFrontierPanel } from "./PortfolioFrontierPanel.tsx";
import { PythonScriptModal } from "./PythonScriptModal.tsx";
import { CoverageBar } from "./CoverageBar.tsx";
import { StrategyRunForm } from "./StrategyRunForm.tsx";
import type { ChartBacktestOverlay } from "./types.ts";

interface BacktesterPanelProps {
  selectedSymbol: string;
  onSelectSymbol?: (symbol: string) => void;
  timeframe: string;
  onOverlayChange?: (overlay: ChartBacktestOverlay | null) => void;
  editorOpen?: boolean;
  onCloseEditor?: () => void;
}

const SIDEBAR_TAB_CLASS =
  "h-8 w-full justify-start gap-2 rounded-sm px-2.5 text-left text-xs shrink-0 data-[state=active]:bg-secondary data-[state=active]:text-secondary-foreground data-[state=active]:shadow-none text-muted-foreground hover:bg-accent-soft hover:text-foreground";

export function BacktesterPanel({
  selectedSymbol,
  onSelectSymbol,
  timeframe,
  onOverlayChange,
  editorOpen = false,
  onCloseEditor,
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
  const [subTab, setSubTab] = useState<"strategy" | "frontier" | "live" | "multi_asset">("strategy");

  const { data: inventory, isLoading: inventoryLoading, isError: inventoryError } = useQuery({
    queryKey: queryKeys.data.inventory(),
    queryFn: () => dataApi.getInventory(),
    staleTime: 15_000,
  });

  const downloadedSymbols = useMemo(() => {
    const seen = new Set<string>();
    const list: string[] = [];
    for (const item of inventory?.items ?? []) {
      if (item.total_bars <= 0 || seen.has(item.display_symbol)) continue;
      seen.add(item.display_symbol);
      list.push(item.display_symbol);
    }
    return list;
  }, [inventory]);

  const pickerValue = downloadedSymbols.includes(selectedSymbol) ? selectedSymbol : "";
  const pickerPlaceholder = inventoryLoading
    ? "Loading…"
    : inventoryError
      ? "Failed to load"
      : downloadedSymbols.length === 0
        ? "No local data"
        : "Select instrument";

  useEffect(() => {
    void backtestApi
      .listScripts()
      .then((list) => {
        setScripts(list);
        if (list.length > 0) {
          setScriptId((prev) => (list.some((s) => s.id === prev) ? prev : list[0]!.id));
        }
      })
      .catch(() => {});
  }, []);

  useEffect(() => {
    if (!activeRun || (activeRun.status !== "queued" && activeRun.status !== "running")) return;
    const timer = setInterval(() => {
      void backtestApi
        .getRun(activeRun.run_id)
        .then((next) => {
          setActiveRun(next);
          if (next.status === "succeeded") {
            void backtestApi.getArtifacts(next.run_id).then((art) => {
              setArtifacts(art);
              if (showOnChart) {
                onOverlayChange?.({ symbol: selectedSymbol, trades: art.trades });
              }
            });
          } else if (next.status === "failed") {
            toast.error("Backtest Failed", next.error ?? "Execution error");
          }
        })
        .catch(() => {});
    }, 750);
    return () => clearInterval(timer);
  }, [activeRun, onOverlayChange, selectedSymbol, showOnChart]);

  const handleRun = async () => {
    setSubmitting(true);
    try {
      const { run_id } = await backtestApi.submit({
        symbols: [selectedSymbol],
        interval,
        start: `${startDate}T00:00:00Z`,
        end: `${endDate}T23:59:00Z`,
        script_id: scriptId,
        params: { fast: Number(fast) || 10, slow: Number(slow) || 20 },
      });
      const initial = await backtestApi.getRun(run_id);
      setActiveRun(initial);
      setArtifacts(null);
    } catch (err) {
      toast.error("Backtest Submit Failed", err instanceof Error ? err.message : "Error");
    } finally {
      setSubmitting(false);
    }
  };

  const handleCancel = async () => {
    if (!activeRun) return;
    try {
      await backtestApi.cancelRun(activeRun.run_id);
      const updated = await backtestApi.getRun(activeRun.run_id);
      setActiveRun(updated);
    } catch (err) {
      toast.error("Cancel Failed", err instanceof Error ? err.message : "Error");
    }
  };

  const toggleMarkers = () => {
    const next = !showOnChart;
    setShowOnChart(next);
    if (next && artifacts) {
      onOverlayChange?.({ symbol: selectedSymbol, trades: artifacts.trades });
    } else {
      onOverlayChange?.(null);
    }
  };

  const isRunning = activeRun?.status === "queued" || activeRun?.status === "running";

  return (
    <div className="flex min-h-0 flex-1 flex-col overflow-hidden text-xs md:flex-row" data-testid="backtester-panel">
      <aside className="w-full shrink-0 border-b border-border p-2 overflow-y-auto md:w-52 md:border-b-0 md:border-r">
        <Tabs
          orientation="vertical"
          value={subTab}
          onValueChange={(v) =>
            setSubTab(v as "strategy" | "frontier" | "live" | "multi_asset")
          }
        >
          <TabsList className="flex h-auto w-full flex-col items-stretch gap-0.5 bg-transparent p-0">
            <TabsTrigger value="strategy" className={SIDEBAR_TAB_CLASS}>
              <TrendingUp className="h-3.5 w-3.5 shrink-0" />
              Strategy & Monte Carlo
            </TabsTrigger>
            <TabsTrigger value="frontier" className={SIDEBAR_TAB_CLASS}>
              <PieChart className="h-3.5 w-3.5 shrink-0" />
              Efficient Frontier
            </TabsTrigger>
            <TabsTrigger value="live" className={SIDEBAR_TAB_CLASS}>
              <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
              Futures & Risk Guard
            </TabsTrigger>
            <TabsTrigger value="multi_asset" className={SIDEBAR_TAB_CLASS}>
              <Globe className="h-3.5 w-3.5 shrink-0" />
              Multi-Asset & MT5
            </TabsTrigger>
          </TabsList>
        </Tabs>
      </aside>

      <div className="min-h-0 min-w-0 flex-1 overflow-auto p-4 space-y-3">
        {subTab === "frontier" ? (
          <PortfolioFrontierPanel />
        ) : subTab === "live" ? (
          <LiveRiskOpsTab selectedSymbol={selectedSymbol} />
        ) : subTab === "multi_asset" ? (
          <MultiAssetBridgeTab selectedSymbol={selectedSymbol} />
        ) : (
          <>
            <div className="space-y-2">
              <h2 className="text-sm font-semibold text-foreground">Strategy & Monte Carlo</h2>
              <div className="flex items-center gap-2">
                <Label htmlFor="backtest-instrument-select" className="text-xs font-normal normal-case">
                  Select instrument:
                </Label>
                <Select
                  value={pickerValue}
                  onValueChange={(sym) => onSelectSymbol?.(sym)}
                  disabled={downloadedSymbols.length === 0}
                >
                  <SelectTrigger
                    id="backtest-instrument-select"
                    aria-label="Backtest instrument"
                    data-testid="backtest-instrument-select"
                    className="w-40 bg-secondary font-mono"
                  >
                    <SelectValue placeholder={pickerPlaceholder} />
                  </SelectTrigger>
                  <SelectContent>
                    {downloadedSymbols.map((sym) => (
                      <SelectItem key={sym} value={sym} className="font-mono">
                        {sym}
                      </SelectItem>
                    ))}
                  </SelectContent>
                </Select>
              </div>
            </div>

            <CoverageBar
              symbol={selectedSymbol}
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

      {editorOpen && (
        <PythonScriptModal
          isOpen={editorOpen}
          scripts={scripts}
          selectedScriptId={scriptId}
          onClose={() => onCloseEditor?.()}
          onSaved={(saved) => {
            setScripts((prev) => [...prev.filter((s) => s.id !== saved.id), saved]);
            setScriptId(saved.id);
          }}
          onDeleted={(deletedId) => {
            setScripts((prev) => prev.filter((s) => s.id !== deletedId));
            setScriptId("sma_crossover");
          }}
        />
      )}
    </div>
  );
}
