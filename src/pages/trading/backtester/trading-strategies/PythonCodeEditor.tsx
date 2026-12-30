import { useCallback, useEffect, useMemo, useRef, useState, type KeyboardEvent, type UIEvent } from "react";
import { cn } from "@/lib/utils";
import { PY_TOKEN_CLASS, tokenizePython } from "./pythonTokenizer.ts";

interface PythonCodeEditorProps {
  value: string;
  readOnly?: boolean;
  onChange: (next: string) => void;
  onKeyDown?: (e: KeyboardEvent<HTMLTextAreaElement>) => void;
  ariaLabel?: string;
  testId?: string;
}

interface CaretPos {
  line: number;
  col: number;
  collapsed: boolean;
}

const BLINK_INTERVAL_MS = 530;

function computeCaretPos(text: string, start: number, end: number): CaretPos {
  let line = 0;
  let lastNl = -1;
  const clamped = Math.min(start, text.length);
  for (let i = 0; i < clamped; i += 1) {
    if (text.charCodeAt(i) === 10) {
      line += 1;
      lastNl = i;
    }
  }
  return { line, col: clamped - lastNl - 1, collapsed: start === end };
}

/**
 * Lightweight VS Code-style Python code editor using theme tokens only.
 * Syncs a syntax-highlighted <pre> layer, active-line highlight, crisp blinking
 * terminal block caret (zero line-1 jump), and line-number gutter behind a <textarea>.
 */
export function PythonCodeEditor({
  value,
  readOnly = false,
  onChange,
  onKeyDown,
  ariaLabel = "Python strategy source code",
  testId = "strategy-code-editor",
}: PythonCodeEditorProps) {
  const preRef = useRef<HTMLPreElement | null>(null);
  const overlayRef = useRef<HTMLDivElement | null>(null);
  const gutterRef = useRef<HTMLDivElement | null>(null);
  const taRef = useRef<HTMLTextAreaElement | null>(null);
  const pointerFocusingRef = useRef(false);
  const blinkTimerRef = useRef<ReturnType<typeof setInterval> | null>(null);

  const [focused, setFocused] = useState(false);
  const [blinkOn, setBlinkOn] = useState(true);
  const [caret, setCaret] = useState<CaretPos>({ line: 0, col: 0, collapsed: true });

  const tokens = useMemo(() => tokenizePython(value), [value]);
  const lineCount = useMemo(() => {
    let count = 1;
    for (let i = 0; i < value.length; i += 1) {
      if (value.charCodeAt(i) === 10) count += 1;
    }
    return count;
  }, [value]);

  const stopBlink = useCallback(() => {
    if (blinkTimerRef.current !== null) {
      clearInterval(blinkTimerRef.current);
      blinkTimerRef.current = null;
    }
  }, []);

  const resetBlink = useCallback(() => {
    stopBlink();
    setBlinkOn(true);
    blinkTimerRef.current = setInterval(() => {
      setBlinkOn((v) => !v);
    }, BLINK_INTERVAL_MS);
  }, [stopBlink]);

  useEffect(() => () => stopBlink(), [stopBlink]);

  const syncCaretAndShow = useCallback(
    (el?: HTMLTextAreaElement | null) => {
      const ta = el ?? taRef.current;
      if (!ta) return;
      setCaret(computeCaretPos(ta.value, ta.selectionStart, ta.selectionEnd));
      setFocused(true);
      resetBlink();
    },
    [resetBlink],
  );

  const syncCaretDeferred = useCallback(() => {
    requestAnimationFrame(() => syncCaretAndShow());
  }, [syncCaretAndShow]);

  const handleScroll = (e: UIEvent<HTMLTextAreaElement>) => {
    const { scrollTop, scrollLeft } = e.currentTarget;
    if (preRef.current) {
      preRef.current.scrollTop = scrollTop;
      preRef.current.scrollLeft = scrollLeft;
    }
    if (overlayRef.current) {
      overlayRef.current.style.transform = `translate(${-scrollLeft}px, ${-scrollTop}px)`;
    }
    if (gutterRef.current) {
      gutterRef.current.scrollTop = scrollTop;
    }
  };

  return (
    <div className="relative flex min-h-0 flex-1 overflow-hidden rounded-sm border border-border bg-input font-mono text-xs leading-5">
      <div
        ref={gutterRef}
        aria-hidden="true"
        className="w-10 shrink-0 select-none overflow-hidden border-r border-border-subtle bg-panel/60 py-2.5 pr-2 text-right text-muted-foreground/60 tabular-nums"
      >
        {Array.from({ length: lineCount }, (_, i) => (
          <div key={i} className={cn("h-5", focused && caret.line === i && "text-foreground")}>
            {i + 1}
          </div>
        ))}
      </div>

      <div className="relative min-h-0 min-w-0 flex-1 overflow-hidden">
        <div ref={overlayRef} aria-hidden="true" className="pointer-events-none absolute inset-0">
          {focused && (
            <div
              style={{ top: `calc(0.625rem + ${caret.line * 1.25}rem)` }}
              className="absolute left-0 right-0 h-5 bg-surface-hover/50"
            />
          )}
          {focused && caret.collapsed && blinkOn && (
            <div
              style={{
                top: `calc(0.625rem + ${caret.line * 1.25}rem)`,
                left: `calc(0.625rem + ${caret.col}ch)`,
              }}
              className="absolute h-5 w-[1ch] bg-foreground/80"
            />
          )}
        </div>

        <pre
          ref={preRef}
          aria-hidden="true"
          className="pointer-events-none relative m-0 h-full w-full overflow-hidden whitespace-pre p-2.5 font-mono text-xs leading-5"
        >
          {tokens.map((tok, i) => (
            <span key={i} className={PY_TOKEN_CLASS[tok.kind]}>
              {tok.text}
            </span>
          ))}
          {value.endsWith("\n") ? " " : null}
        </pre>

        <textarea
          ref={taRef}
          value={value}
          readOnly={readOnly}
          onChange={(e) => {
            onChange(e.target.value);
            syncCaretAndShow(e.currentTarget);
          }}
          onPointerDown={() => {
            pointerFocusingRef.current = true;
          }}
          onFocus={(e) => {
            // Defer pointer-driven focus until click/pointerUp so the browser finishes
            // placing selectionStart at the clicked line (prevents line-1 flash/jump).
            if (pointerFocusingRef.current) return;
            syncCaretAndShow(e.currentTarget);
          }}
          onPointerUp={(e) => {
            pointerFocusingRef.current = false;
            syncCaretAndShow(e.currentTarget);
          }}
          onClick={(e) => {
            pointerFocusingRef.current = false;
            syncCaretAndShow(e.currentTarget);
          }}
          onBlur={() => {
            pointerFocusingRef.current = false;
            stopBlink();
            setFocused(false);
          }}
          onKeyUp={(e) => syncCaretAndShow(e.currentTarget)}
          onSelect={(e) => {
            if (!pointerFocusingRef.current) syncCaretAndShow(e.currentTarget);
          }}
          onKeyDown={(e) => {
            onKeyDown?.(e);
            syncCaretDeferred();
          }}
          onScroll={handleScroll}
          spellCheck={false}
          autoCapitalize="off"
          autoComplete="off"
          autoCorrect="off"
          aria-label={ariaLabel}
          data-testid={testId}
          className={cn(
            "absolute inset-0 h-full w-full resize-none overflow-auto whitespace-pre border-0 bg-transparent p-2.5 font-mono text-xs leading-5 text-transparent caret-transparent selection:bg-accent-soft/70 focus:outline-none",
            readOnly && "cursor-text",
          )}
        />
      </div>
    </div>
  );
}
