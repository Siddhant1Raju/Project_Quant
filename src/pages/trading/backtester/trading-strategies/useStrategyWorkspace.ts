import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import {
  backtestApi,
  type BacktestArtifactsDto,
  type BacktestRunDto,
  type BacktestTradeDto,
  type VettedScript,
} from "../../../../services/api/backtestClient.ts";
import type { DataInventoryItemDto } from "../../../../services/api/dataClient.ts";
import { toast } from "../../../../services/toast.ts";
import { makeQueuedRunStub, useBacktestPoll } from "../useBacktestPoll.ts";
import {
  defaultParamsJsonForScript,
  intervalToSeconds,
  msToUtcDate,
  parseParamsJson,
  tradeTimeToSec,
} from "./strategyHelpers.ts";
import { useScriptEditor } from "./useScriptEditor.ts";

interface RunTargetMeta {
  runId: string;
  itemKey: string;
  interval: string;
}

interface UseStrategyWorkspaceParams {
  initialSymbol: string;
  timeframe: string;
  scripts: VettedScript[];
  inventoryItems: DataInventoryItemDto[];
  onScriptSaved: (script: VettedScript) => void;
  onScriptDeleted: (scriptId: string) => void;
}

/** Coordinates Trading Strategies script editor, local instrument/params, and backtest polling. */
export function useStrategyWorkspace({
  initialSymbol,
  timeframe,
  scripts,
  inventoryItems,
  onScriptSaved,
  onScriptDeleted,
}: UseStrategyWorkspaceParams) {
  const [itemKey, setItemKey] = useState("");
  const [interval, setIntervalVal] = useState(timeframe || "1h");
  const [startDate, setStartDate] = useState("2025-01-01");
  const [endDate, setEndDate] = useState("2025-03-31");
  const [fast, setFast] = useState("10");
  const [slow, setSlow] = useState("20");
  const [paramsJson, setParamsJson] = useState(() => defaultParamsJsonForScript("sma_crossover"));

  const [activeRun, setActiveRun] = useState<BacktestRunDto | null>(null);
  const [runMeta, setRunMeta] = useState<RunTargetMeta | null>(null);
  const [artifacts, setArtifacts] = useState<BacktestArtifactsDto | null>(null);
  const [submitting, setSubmitting] = useState(false);
  const [showMarkers, setShowMarkers] = useState(true);
  const [jumpTarget, setJumpTarget] = useState<{ beforeTs: number; token: number } | null>(null);

  const initializedItemRef = useRef(false);
  const latestRunIdRef = useRef<string | null>(null);
  const runMetaRef = useRef<RunTargetMeta | null>(null);
  runMetaRef.current = runMeta;
  const selectionRef = useRef({ itemKey, interval });
  selectionRef.current = { itemKey, interval };
  const jumpTokenRef = useRef(0);
  const activeRunRef = useRef<BacktestRunDto | null>(null);
  activeRunRef.current = activeRun;
  const nextJump = (beforeTs: number) => setJumpTarget({ beforeTs, token: ++jumpTokenRef.current });

  const { isActive: isRunning, elapsedSec } = useBacktestPoll(activeRun, {
    onUpdate: (next) => {
      if (latestRunIdRef.current === next.run_id) setActiveRun(next);
    },
    onSucceeded: (next) => {
      void backtestApi
        .getArtifacts(next.run_id)
        .then((art) => {
          if (latestRunIdRef.current !== next.run_id) return;
          setArtifacts(art);
          const meta = runMetaRef.current;
          const sel = selectionRef.current;
          if (!meta || meta.runId !== next.run_id || meta.itemKey !== sel.itemKey || meta.interval !== sel.interval) return;
          const endMs = Date.parse(next.end_ts);
          const endSec = Number.isFinite(endMs) ? Math.floor(endMs / 1000) : undefined;
          const lastTradeSec = art.trades.length > 0 ? tradeTimeToSec(art.trades[art.trades.length - 1]!.time) : null;
          const target = lastTradeSec !== null ? lastTradeSec + intervalToSeconds(next.interval) * 20 : endSec;
          if (target !== undefined) nextJump(target);
        })
        .catch((err) => {
          if (latestRunIdRef.current === next.run_id) {
            toast.error("Failed to Load Artifacts", err instanceof Error ? err.message : "Error");
          }
        });
    },
    onFailed: (next) => {
      if (latestRunIdRef.current === next.run_id) {
        toast.error("Backtest Failed", next.error ?? "Execution error");
      }
    },
  });

  const isRunningRef = useRef(false);
  isRunningRef.current = isRunning;

  const isMutationLocked = useCallback(
    (scriptId: string | null) =>
      isRunningRef.current && scriptId !== null && activeRunRef.current?.script_id === scriptId,
    [],
  );

  const onDeletedCleanup = useCallback((deletingId: string) => {
    if (activeRunRef.current?.script_id === deletingId) {
      latestRunIdRef.current = null;
      setActiveRun(null);
      setRunMeta(null);
      setArtifacts(null);
    }
  }, []);

  const editor = useScriptEditor({
    scripts,
    onScriptSaved,
    onScriptDeleted,
    onScriptLoaded: setParamsJson,
    onDeletedCleanup,
    isMutationLocked,
  });

  const selectedItem = useMemo(
    () => inventoryItems.find((i) => i.key === itemKey) ?? null,
    [inventoryItems, itemKey],
  );

  useEffect(() => {
    if (initializedItemRef.current || inventoryItems.length === 0) return;
    initializedItemRef.current = true;
    const preferred =
      inventoryItems.find((i) => i.display_symbol === initialSymbol) ?? inventoryItems[0]!;
    setItemKey(preferred.key);
    if (preferred.first_ts !== null && preferred.last_ts !== null) {
      setStartDate(msToUtcDate(preferred.first_ts));
      setEndDate(msToUtcDate(preferred.last_ts));
    }
    const stored = preferred.intervals.map((d) => d.interval);
    if (!stored.includes("1m") && stored.length > 0 && !stored.includes(interval)) {
      setIntervalVal(stored[0]!);
    }
  }, [inventoryItems, initialSymbol, interval]);

  const mutationLocked =
    isRunning && editor.selectedScriptId !== null && activeRun?.script_id === editor.selectedScriptId;
  const isSmaCrossover = editor.selectedScriptId === "sma_crossover";
  const parsedJson = useMemo(
    () => (isSmaCrossover ? { ok: true as const, value: {} } : parseParamsJson(paramsJson)),
    [isSmaCrossover, paramsJson],
  );
  const paramsError = parsedJson.ok ? null : parsedJson.error;
  const datesValid = Boolean(startDate && endDate && startDate <= endDate);
  const runMatchesSelection = Boolean(
    runMeta && selectedItem && runMeta.itemKey === selectedItem.key && runMeta.interval === interval,
  );

  const handleSelectItemKey = (key: string) => {
    setItemKey(key);
    const next = inventoryItems.find((i) => i.key === key);
    if (next) {
      if (next.first_ts != null && next.last_ts != null) {
        setStartDate(msToUtcDate(next.first_ts));
        setEndDate(msToUtcDate(next.last_ts));
      }
      const stored = next.intervals.map((d) => d.interval);
      if (!stored.includes("1m") && stored.length > 0 && !stored.includes(interval)) {
        setIntervalVal(stored[0]!);
      }
    }
    setJumpTarget(null);
  };

  const handleSelectInterval = (tf: string) => {
    setIntervalVal(tf);
    setJumpTarget(null);
  };

  const handleTest = async () => {
    if (!selectedItem || isRunning || submitting || editor.saving || !parsedJson.ok || !datesValid) {
      return;
    }
    let targetScriptId = editor.selectedScriptId;
    if (!editor.viewingBuiltin && (editor.isDirty || !targetScriptId)) {
      const saved = await editor.saveCurrentScript();
      if (!saved) return;
      targetScriptId = saved.id;
    }
    if (!targetScriptId) return;

    const fastVal = Number.parseInt(fast, 10);
    const slowVal = Number.parseInt(slow, 10);
    const params: Record<string, unknown> = isSmaCrossover
      ? {
          fast: Number.isFinite(fastVal) && fastVal > 0 ? fastVal : 10,
          slow: Number.isFinite(slowVal) && slowVal > 0 ? slowVal : 20,
        }
      : parsedJson.value;

    setSubmitting(true);
    try {
      const { run_id } = await backtestApi.submit({
        symbols: [selectedItem.venue_symbol],
        venue: selectedItem.venue,
        interval,
        start: `${startDate}T00:00:00Z`,
        end: `${endDate}T23:59:59Z`,
        script_id: targetScriptId,
        params,
      });
      latestRunIdRef.current = run_id;
      setRunMeta({ runId: run_id, itemKey: selectedItem.key, interval });
      setArtifacts(null);
      setActiveRun(
        makeQueuedRunStub({
          run_id,
          script_id: targetScriptId,
          instrument_ids: [selectedItem.venue_symbol],
          interval,
          start_ts: `${startDate}T00:00:00Z`,
          end_ts: `${endDate}T23:59:59Z`,
          params,
          venue: selectedItem.venue,
        }),
      );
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

  const jumpToTrade = (trade: BacktestTradeDto) => {
    const sec = tradeTimeToSec(trade.time);
    if (sec !== null) nextJump(sec + intervalToSeconds(interval) * 60);
  };

  return {
    ...editor,
    mutationLocked,
    selectedItem, interval, setIntervalVal: handleSelectInterval, startDate, setStartDate, endDate, setEndDate,
    isSmaCrossover, fast, setFast, slow, setSlow, paramsJson, setParamsJson, paramsError,
    needsSaveFirst: !editor.viewingBuiltin && (editor.isDirty || !editor.selectedScriptId),
    canSubmit: Boolean(selectedItem) && parsedJson.ok && datesValid && !editor.saving,
    activeRun: isRunning || runMatchesSelection ? activeRun : null,
    artifacts: runMatchesSelection ? artifacts : null,
    isRunning, elapsedSec, submitting,
    showMarkers, setShowMarkers, jumpTarget,
    handleSelectItemKey, handleTest, handleCancel, jumpToTrade,
  };
}
