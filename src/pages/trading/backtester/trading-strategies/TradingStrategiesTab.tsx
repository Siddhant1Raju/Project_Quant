import { useEffect, useState } from "react";
import type { VettedScript } from "../../../../services/api/backtestClient.ts";
import type { DataInventoryItemDto } from "../../../../services/api/dataClient.ts";
import { StrategyCodePane } from "./StrategyCodePane.tsx";
import { msToUtcDate } from "./strategyHelpers.ts";
import { StrategyPreviewChart } from "./StrategyPreviewChart.tsx";
import { StrategyTestPane } from "./StrategyTestPane.tsx";
import { useResizableSplit } from "./useResizableSplit.ts";
import { useStrategyWorkspace } from "./useStrategyWorkspace.ts";

interface TradingStrategiesTabProps {
  initialSymbol: string;
  timeframe: string;
  scripts: VettedScript[];
  inventoryItems: DataInventoryItemDto[];
  inventoryLoading: boolean;
  inventoryError: boolean;
  onScriptSaved: (script: VettedScript) => void;
  onScriptDeleted: (scriptId: string) => void;
}

/** Trading Strategies section: split code editor + test pane above a resizable local-data chart preview. */
export function TradingStrategiesTab({
  initialSymbol,
  timeframe,
  scripts,
  inventoryItems,
  inventoryLoading,
  inventoryError,
  onScriptSaved,
  onScriptDeleted,
}: TradingStrategiesTabProps) {
  const { containerRef, ratio, dragging, onPointerDown } = useResizableSplit();
  const [chartMaximized, setChartMaximized] = useState(false);

  useEffect(() => {
    if (!chartMaximized) return;
    const onKeyDown = (e: KeyboardEvent) => {
      if (e.key === "Escape") setChartMaximized(false);
    };
    window.addEventListener("keydown", onKeyDown);
    return () => window.removeEventListener("keydown", onKeyDown);
  }, [chartMaximized]);

  const ws = useStrategyWorkspace({
    initialSymbol,
    timeframe,
    scripts,
    inventoryItems,
    onScriptSaved,
    onScriptDeleted,
  });
  const trades = ws.artifacts?.trades ?? [];

  return (
    <div
      ref={containerRef}
      data-testid="trading-strategies-tab"
      className="flex h-full min-h-0 flex-1 flex-col overflow-hidden"
    >
      <div
        style={chartMaximized ? undefined : { height: `${(ratio * 100).toFixed(2)}%` }}
        className={
          chartMaximized
            ? "hidden"
            : "grid min-h-0 grid-cols-1 gap-2 overflow-hidden lg:grid-cols-2"
        }
      >
        <StrategyCodePane
          scripts={scripts}
          selectedScriptId={ws.selectedScriptId}
          viewingBuiltin={ws.viewingBuiltin}
          isDirty={ws.isDirty}
          mutationLocked={ws.mutationLocked}
          name={ws.name}
          description={ws.description}
          source={ws.source}
          astErrors={ws.astErrors}
          astOk={ws.astOk}
          astBuiltin={ws.astBuiltin}
          saving={ws.saving}
          validating={ws.validating}
          onSelectScript={(id) => {
            const s = scripts.find((x) => x.id === id);
            if (s) ws.loadScriptIntoEditor(s);
          }}
          onNewTemplate={ws.handleNewTemplate}
          onChangeName={ws.setName}
          onChangeDescription={ws.setDescription}
          onChangeSource={(v) => {
            ws.setSource(v);
            ws.setAstOk(false);
            ws.setAstBuiltin(false);
          }}
          onValidate={() => void ws.handleValidate()}
          onSave={() => void ws.saveCurrentScript()}
          onDelete={() => void ws.handleDelete()}
          onRunShortcut={() => void ws.handleTest()}
        />

        <StrategyTestPane
          inventoryItems={inventoryItems}
          inventoryLoading={inventoryLoading}
          inventoryError={inventoryError}
          selectedItem={ws.selectedItem}
          interval={ws.interval}
          startDate={ws.startDate}
          endDate={ws.endDate}
          isSmaCrossover={ws.isSmaCrossover}
          fast={ws.fast}
          slow={ws.slow}
          paramsJson={ws.paramsJson}
          paramsError={ws.paramsError}
          needsSaveFirst={ws.needsSaveFirst}
          canSubmit={ws.canSubmit}
          isRunning={ws.isRunning}
          elapsedSec={ws.elapsedSec}
          submitting={ws.submitting}
          activeRun={ws.activeRun}
          artifacts={ws.artifacts}
          onSelectItemKey={ws.handleSelectItemKey}
          onSelectInterval={ws.setIntervalVal}
          onChangeStartDate={ws.setStartDate}
          onChangeEndDate={ws.setEndDate}
          onFitRange={() => {
            if (ws.selectedItem?.first_ts != null && ws.selectedItem.last_ts != null) {
              ws.setStartDate(msToUtcDate(ws.selectedItem.first_ts));
              ws.setEndDate(msToUtcDate(ws.selectedItem.last_ts));
            }
          }}
          onChangeFast={ws.setFast}
          onChangeSlow={ws.setSlow}
          onChangeParamsJson={ws.setParamsJson}
          onTest={() => void ws.handleTest()}
          onCancel={() => void ws.handleCancel()}
          onSelectTrade={ws.jumpToTrade}
        />
      </div>

      <div
        role="separator"
        aria-orientation="horizontal"
        aria-label="Resize strategy workspace and chart preview"
        onPointerDown={onPointerDown}
        className={
          chartMaximized
            ? "hidden"
            : `flex h-2.5 shrink-0 cursor-row-resize items-center justify-center ${
                dragging ? "bg-accent-soft" : "hover:bg-surface-hover"
              }`
        }
      >
        <div className="h-0.5 w-12 rounded-full bg-border" />
      </div>

      <StrategyPreviewChart
        item={ws.selectedItem}
        interval={ws.interval}
        trades={trades}
        showMarkers={ws.showMarkers}
        isMaximized={chartMaximized}
        jumpTarget={ws.jumpTarget}
        onToggleMarkers={() => ws.setShowMarkers((v) => !v)}
        onToggleMaximize={() => setChartMaximized((v) => !v)}
      />
    </div>
  );
}
