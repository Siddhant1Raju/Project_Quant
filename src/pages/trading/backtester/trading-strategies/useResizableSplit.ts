import { useCallback, useEffect, useRef, useState, type PointerEvent as ReactPointerEvent } from "react";
import { clampSplitRatio, DEFAULT_SPLIT_RATIO } from "./strategyHelpers.ts";

const STORAGE_KEY = "trading_strategies_split_ratio";

function readInitialRatio(): number {
  try {
    const raw = localStorage.getItem(STORAGE_KEY);
    if (raw) {
      const parsed = Number(raw);
      if (Number.isFinite(parsed)) return Math.min(0.8, Math.max(0.25, parsed));
    }
  } catch {
    /* storage unavailable */
  }
  return DEFAULT_SPLIT_RATIO;
}

/** Pointer-capture vertical split hook with document.body select-none safety and persistence. */
export function useResizableSplit() {
  const containerRef = useRef<HTMLDivElement | null>(null);
  const [ratio, setRatio] = useState<number>(readInitialRatio);
  const [dragging, setDragging] = useState(false);

  const ratioRef = useRef(ratio);
  ratioRef.current = ratio;

  useEffect(() => {
    if (!dragging) return;
    document.body.classList.add("select-none");
    return () => {
      document.body.classList.remove("select-none");
    };
  }, [dragging]);

  const onPointerDown = useCallback((e: ReactPointerEvent<HTMLDivElement>) => {
    if (e.button !== 0) return;
    e.preventDefault();
    const target = e.currentTarget;
    target.setPointerCapture(e.pointerId);
    setDragging(true);

    const onMove = (ev: PointerEvent) => {
      const el = containerRef.current;
      if (!el) return;
      const rect = el.getBoundingClientRect();
      if (rect.height <= 0) return;
      const next = clampSplitRatio((ev.clientY - rect.top) / rect.height, rect.height);
      ratioRef.current = next;
      setRatio(next);
    };

    const finish = () => {
      setDragging(false);
      target.removeEventListener("pointermove", onMove);
      target.removeEventListener("pointerup", finish);
      target.removeEventListener("pointercancel", finish);
      target.removeEventListener("lostpointercapture", finish);
      try {
        localStorage.setItem(STORAGE_KEY, ratioRef.current.toFixed(4));
      } catch {
        /* storage unavailable */
      }
    };

    target.addEventListener("pointermove", onMove);
    target.addEventListener("pointerup", finish);
    target.addEventListener("pointercancel", finish);
    target.addEventListener("lostpointercapture", finish);
  }, []);

  return { containerRef, ratio, dragging, onPointerDown };
}
