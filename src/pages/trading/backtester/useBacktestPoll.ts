import { useEffect, useRef, useState } from "react";
import { backtestApi, type BacktestRunDto } from "../../../services/api/backtestClient.ts";

interface UseBacktestPollOptions {
  intervalMs?: number;
  onUpdate: (run: BacktestRunDto) => void;
  onSucceeded?: (run: BacktestRunDto) => void;
  onFailed?: (run: BacktestRunDto) => void;
}

const MAX_BACKOFF_MS = 8_000;

function isTerminalPollError(err: unknown): boolean {
  const msg = err instanceof Error ? err.message : "";
  return /\b(401|403|404)\b/.test(msg);
}

/** Builds a minimal queued BacktestRunDto stub so polling survives an immediate getRun() failure. */
export function makeQueuedRunStub(
  init: Partial<BacktestRunDto> & { run_id: string },
): BacktestRunDto {
  return {
    status: "queued",
    attempts: 0,
    cancel_requested: false,
    script_id: null,
    instrument_ids: [],
    interval: "",
    start_ts: "",
    end_ts: "",
    params: {},
    metrics: null,
    error: null,
    created_at: new Date().toISOString(),
    started_at: null,
    finished_at: null,
    ...init,
  };
}

/**
 * Polls an active queued/running backtest job using chained setTimeout so slow
 * responses never overlap or fire duplicate terminal callbacks. Keeps elapsed
 * timer in a separate effect so queued → running doesn't restart polling.
 */
export function useBacktestPoll(
  activeRun: BacktestRunDto | null,
  { intervalMs = 750, onUpdate, onSucceeded, onFailed }: UseBacktestPollOptions,
): { isActive: boolean; elapsedSec: number } {
  const status = activeRun?.status ?? null;
  const isActive = status === "queued" || status === "running";
  const [elapsedSec, setElapsedSec] = useState(0);
  const runId = activeRun?.run_id ?? null;
  const startedAt = activeRun?.started_at ?? null;
  const createdAt = activeRun?.created_at ?? null;

  const cbRef = useRef({ onUpdate, onSucceeded, onFailed });
  cbRef.current = { onUpdate, onSucceeded, onFailed };
  const runningObservedAtRef = useRef<{ runId: string; ms: number } | null>(null);

  useEffect(() => {
    if (!runId || !isActive) {
      setElapsedSec(0);
      runningObservedAtRef.current = null;
      return;
    }
    let anchorMs: number;
    if (status === "running") {
      if (startedAt && Number.isFinite(Date.parse(startedAt))) {
        anchorMs = Date.parse(startedAt);
      } else {
        if (runningObservedAtRef.current?.runId !== runId) {
          runningObservedAtRef.current = { runId, ms: Date.now() };
        }
        anchorMs = runningObservedAtRef.current.ms;
      }
    } else {
      const createdMs = createdAt ? Date.parse(createdAt) : Date.now();
      anchorMs = Number.isFinite(createdMs) ? createdMs : Date.now();
    }

    const updateElapsed = () =>
      setElapsedSec(Math.max(0, Math.floor((Date.now() - anchorMs) / 1000)));
    updateElapsed();
    const tickTimer = setInterval(updateElapsed, 1000);
    return () => clearInterval(tickTimer);
  }, [runId, isActive, status, startedAt, createdAt]);

  useEffect(() => {
    if (!runId || !isActive) return;

    let cancelled = false;
    let settled = false;
    let failures = 0;
    let pollTimer: ReturnType<typeof setTimeout> | null = null;

    const scheduleNext = () => {
      if (cancelled || settled) return;
      const delay = failures === 0 ? intervalMs : Math.min(MAX_BACKOFF_MS, intervalMs * 2 ** failures);
      pollTimer = setTimeout(runPoll, delay);
    };

    const runPoll = () => {
      if (cancelled || settled) return;
      void backtestApi
        .getRun(runId)
        .then((next) => {
          failures = 0;
          if (cancelled || settled) return;
          cbRef.current.onUpdate(next);
          if (next.status === "succeeded") {
            settled = true;
            cbRef.current.onSucceeded?.(next);
          } else if (next.status === "failed") {
            settled = true;
            cbRef.current.onFailed?.(next);
          } else if (next.status === "canceled") {
            settled = true;
          }
        })
        .catch((err) => {
          failures += 1;
          if (isTerminalPollError(err)) {
            settled = true;
            if (!cancelled) {
              cbRef.current.onFailed?.(
                makeQueuedRunStub({
                  run_id: runId,
                  status: "failed",
                  error: err instanceof Error ? err.message : "Run unavailable",
                  finished_at: new Date().toISOString(),
                }),
              );
            }
          }
        })
        .finally(scheduleNext);
    };

    scheduleNext();

    return () => {
      cancelled = true;
      if (pollTimer !== null) clearTimeout(pollTimer);
    };
  }, [runId, isActive, intervalMs]);

  return { isActive, elapsedSec };
}
