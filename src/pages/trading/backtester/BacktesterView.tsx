import { Code2, FlaskConical } from "lucide-react";
import { useState } from "react";
import { Button } from "@/components/ui/button";
import { useTradingStore } from "../../../services/store.tsx";
import { BacktesterPanel } from "./BacktesterPanel.tsx";
import type { ChartBacktestOverlay } from "./types.ts";

interface BacktesterViewProps {
  timeframe: string;
  onOverlayChange?: (overlay: ChartBacktestOverlay | null) => void;
}

/** Full-screen Backtester workspace (replaces the live chart; local data only). */
export function BacktesterView({
  timeframe,
  onOverlayChange,
}: BacktesterViewProps) {
  const selectedSymbol = useTradingStore((s) => s.selectedSymbol);
  const setSelectedSymbol = useTradingStore((s) => s.setSelectedSymbol);
  const [editorOpen, setEditorOpen] = useState(false);

  return (
    <div
      className="flex min-h-0 min-w-0 flex-1 flex-col bg-background"
      data-testid="backtester-view"
    >
      <div className="flex flex-wrap items-center gap-2 border-b border-border px-3 py-1.5">
        <div className="flex items-center gap-2">
          <FlaskConical className="h-4 w-4 text-primary" />
          <div>
            <div className="text-sm font-semibold text-foreground">Backtester</div>
            <div className="text-xs text-muted-foreground">
              Runs only on downloaded local data — never live
            </div>
          </div>
        </div>

        <Button
          type="button"
          size="sm"
          variant="outline"
          onClick={() => setEditorOpen(true)}
          className="ml-auto h-7 gap-1 px-2.5 text-xs"
        >
          <Code2 className="h-3.5 w-3.5" />
          Python Scripts
        </Button>
      </div>

      <div className="flex min-h-0 flex-1 overflow-hidden">
        <BacktesterPanel
          selectedSymbol={selectedSymbol}
          onSelectSymbol={setSelectedSymbol}
          timeframe={timeframe}
          onOverlayChange={onOverlayChange}
          editorOpen={editorOpen}
          onCloseEditor={() => setEditorOpen(false)}
        />
      </div>
    </div>
  );
}
