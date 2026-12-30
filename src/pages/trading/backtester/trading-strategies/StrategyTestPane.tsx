import { CalendarRange, Clock, Play, Square, TriangleAlert } from "lucide-react";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { DatePicker } from "@/components/ui/date-picker";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import { Select, SelectContent, SelectItem, SelectTrigger, SelectValue } from "@/components/ui/select";
import type {
  BacktestArtifactsDto,
  BacktestRunDto,
  BacktestTradeDto,
} from "../../../../services/api/backtestClient.ts";
import type { DataInventoryItemDto } from "../../../../services/api/dataClient.ts";
import { CoverageBar } from "../CoverageBar.tsx";
import { WORKER_RUN_TIMEOUT_SEC } from "./strategyHelpers.ts";
import { StrategyTradesSummary } from "./StrategyTradesSummary.tsx";

const STANDARD_INTERVALS = ["1m", "5m", "15m", "30m", "1h", "4h", "1d", "1w"] as const;

interface StrategyTestPaneProps {
  inventoryItems: DataInventoryItemDto[];
  inventoryLoading: boolean;
  inventoryError: boolean;
  selectedItem: DataInventoryItemDto | null;
  interval: string;
  startDate: string;
  endDate: string;
  isSmaCrossover: boolean;
  fast: string;
  slow: string;
  paramsJson: string;
  paramsError: string | null;
  needsSaveFirst: boolean;
  canSubmit: boolean;
  isRunning: boolean;
  elapsedSec: number;
  submitting: boolean;
  activeRun: BacktestRunDto | null;
  artifacts: BacktestArtifactsDto | null;
  onSelectItemKey: (key: string) => void;
  onSelectInterval: (tf: string) => void;
  onChangeStartDate: (d: string) => void;
  onChangeEndDate: (d: string) => void;
  onFitRange: () => void;
  onChangeFast: (v: string) => void;
  onChangeSlow: (v: string) => void;
  onChangeParamsJson: (v: string) => void;
  onTest: () => void;
  onCancel: () => void;
  onSelectTrade: (trade: BacktestTradeDto) => void;
}

/** Top-right pane: venue-aware local test controls, run status bar, metrics, and clickable trades. */
export function StrategyTestPane({
  inventoryItems,
  inventoryLoading,
  inventoryError,
  selectedItem,
  interval,
  startDate,
  endDate,
  isSmaCrossover,
  fast,
  slow,
  paramsJson,
  paramsError,
  needsSaveFirst,
  canSubmit,
  isRunning,
  elapsedSec,
  submitting,
  activeRun,
  artifacts,
  onSelectItemKey,
  onSelectInterval,
  onChangeStartDate,
  onChangeEndDate,
  onFitRange,
  onChangeFast,
  onChangeSlow,
  onChangeParamsJson,
  onTest,
  onCancel,
  onSelectTrade,
}: StrategyTestPaneProps) {
  const storedSet = new Set(selectedItem?.intervals.map((i) => i.interval) ?? []);
  const has1m = storedSet.has("1m");
  const placeholder = inventoryLoading
    ? "Loading…"
    : inventoryError
      ? "Failed to load"
      : inventoryItems.length === 0
        ? "No local data"
        : "Select instrument";

  const statusVariant =
    activeRun?.status === "succeeded"
      ? "success"
      : activeRun?.status === "failed"
        ? "destructive"
        : activeRun?.status === "queued" || activeRun?.status === "running"
          ? "warning"
          : "outline";

  return (
    <Card className="flex min-h-0 min-w-0 flex-col overflow-hidden bg-card border-border">
      <div className="flex flex-wrap items-center justify-between gap-2 border-b border-border bg-panel-header px-2.5 py-1.5">
        <span className="text-xs font-semibold text-foreground">Test on Downloaded Data</span>
        <div className="flex items-center gap-1.5">
          {isRunning ? (
            <Button type="button" size="sm" variant="destructive" onClick={onCancel} className="h-7 gap-1 px-2.5 text-xs">
              <Square className="h-3 w-3" />
              Cancel
            </Button>
          ) : (
            <Button
              type="button"
              size="sm"
              variant="default"
              loading={submitting}
              disabled={!canSubmit}
              onClick={onTest}
              data-testid="strategy-test-btn"
              className="h-7 gap-1 px-2.5 text-xs"
            >
              <Play className="h-3 w-3" />
              {needsSaveFirst ? "Save & Test" : "Test"}
            </Button>
          )}
        </div>
      </div>

      <div className="flex min-h-0 flex-1 flex-col gap-2 overflow-y-auto p-2.5">
        <div className="flex flex-wrap items-end gap-2">
          <div className="space-y-1">
            <Label>Instrument (venue)</Label>
            <Select
              value={selectedItem?.key ?? ""}
              onValueChange={onSelectItemKey}
              disabled={inventoryItems.length === 0}
            >
              <SelectTrigger className="h-7 w-48 bg-secondary font-mono text-xs" aria-label="Strategy test instrument">
                <SelectValue placeholder={placeholder} />
              </SelectTrigger>
              <SelectContent>
                {inventoryItems.map((it) => (
                  <SelectItem key={it.key} value={it.key} className="font-mono text-xs">
                    {it.display_symbol} · {it.source_label}
                  </SelectItem>
                ))}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1">
            <Label>Interval</Label>
            <Select value={interval} onValueChange={onSelectInterval}>
              <SelectTrigger className="h-7 w-20 bg-secondary font-mono text-xs" aria-label="Test interval">
                <SelectValue />
              </SelectTrigger>
              <SelectContent>
                {STANDARD_INTERVALS.map((tf) => {
                  const covered = storedSet.has(tf) || has1m;
                  return (
                    <SelectItem key={tf} value={tf} className="font-mono text-xs">
                      {tf}
                      {selectedItem && !covered ? " (missing)" : ""}
                    </SelectItem>
                  );
                })}
              </SelectContent>
            </Select>
          </div>

          <div className="space-y-1">
            <Label>Start UTC</Label>
            <DatePicker value={startDate} max={endDate || undefined} onChange={onChangeStartDate} aria-label="Test Start UTC" />
          </div>

          <div className="space-y-1">
            <Label>End UTC</Label>
            <DatePicker value={endDate} min={startDate || undefined} onChange={onChangeEndDate} aria-label="Test End UTC" />
          </div>

          <Button
            type="button"
            size="sm"
            variant="outline"
            disabled={!selectedItem || selectedItem.first_ts === null || selectedItem.last_ts === null}
            onClick={onFitRange}
            className="h-7 gap-1 px-2 text-xs"
            title="Fit dates to downloaded range"
          >
            <CalendarRange className="h-3 w-3" />
            Fit range
          </Button>

          {selectedItem && (
            <CoverageBar
              compact
              symbol={selectedItem.venue_symbol}
              venue={selectedItem.venue}
              interval={interval}
              startDate={startDate}
              endDate={endDate}
            />
          )}
        </div>

        {isSmaCrossover ? (
          <div className="flex items-end gap-2">
            <div className="space-y-1">
              <Label>Fast</Label>
              <Input type="number" value={fast} onChange={(e) => onChangeFast(e.target.value)} className="h-7 w-16 font-mono text-xs" />
            </div>
            <div className="space-y-1">
              <Label>Slow</Label>
              <Input type="number" value={slow} onChange={(e) => onChangeSlow(e.target.value)} className="h-7 w-16 font-mono text-xs" />
            </div>
          </div>
        ) : (
          <div className="space-y-1">
            <Label>Params JSON</Label>
            <textarea
              value={paramsJson}
              onChange={(e) => onChangeParamsJson(e.target.value)}
              rows={2}
              spellCheck={false}
              aria-label="Strategy params JSON"
              className="w-full rounded-sm border border-border bg-secondary px-2 py-1 font-mono text-xs text-foreground resize-y"
            />
            {paramsError && <div className="text-2xs text-destructive">{paramsError}</div>}
          </div>
        )}

        {activeRun && (
          <div className="flex flex-wrap items-center gap-2 rounded-sm border border-border bg-secondary/40 px-2 py-1 text-2xs font-mono">
            <Badge variant={statusVariant} className="uppercase">
              {activeRun.status}
            </Badge>
            <span className="text-muted-foreground">#{activeRun.run_id.slice(0, 8)}</span>
            {activeRun.status === "queued" && (
              <span className="text-warning flex items-center gap-1">
                <Clock className="h-3 w-3" />
                Waiting for single worker ({elapsedSec}s)
              </span>
            )}
            {activeRun.status === "running" && (
              <span className="text-foreground flex items-center gap-1">
                <Clock className="h-3 w-3" />
                {elapsedSec}s / {WORKER_RUN_TIMEOUT_SEC}s max
              </span>
            )}
            <span className="text-muted-foreground ml-auto">
              {activeRun.interval} · {activeRun.start_ts.slice(0, 10)} → {activeRun.end_ts.slice(0, 10)}
            </span>
            {activeRun.error && (
              <div className="flex w-full items-start gap-1 text-destructive">
                <TriangleAlert className="mt-0.5 h-3 w-3 shrink-0" />
                <span className="break-words">{activeRun.error}</span>
              </div>
            )}
          </div>
        )}

        {artifacts && <StrategyTradesSummary artifacts={artifacts} onSelectTrade={onSelectTrade} />}
      </div>
    </Card>
  );
}
