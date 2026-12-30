import { useQuery } from "@tanstack/react-query";
import { CheckCircle2, Loader2, TriangleAlert } from "lucide-react";
import { Tooltip, TooltipContent, TooltipTrigger } from "@/components/ui/tooltip";
import { dataApi } from "../../../services/api/dataClient.ts";
import { queryKeys } from "../../../services/queries/keys.ts";
import { missingLocalMonths } from "../../../lib/dataCoverage.ts";
import { cn } from "@/lib/utils.ts";

interface CoverageBarProps {
  symbol: string;
  venue?: string;
  interval: string;
  startDate: string;
  endDate: string;
  /** Render as a compact h-7 w-7 status icon with hover tooltip instead of a full banner row. */
  compact?: boolean;
}

type CoverageState =
  | { kind: "loading"; label: string; detail: string }
  | { kind: "ready"; label: string; detail: string; downloaded: string }
  | { kind: "warning"; label: string; detail: string; downloaded?: string };

/** "Local data only" status indicator: downloaded coverage vs the selected backtest window. */
export function CoverageBar({
  symbol,
  venue,
  interval,
  startDate,
  endDate,
  compact = false,
}: CoverageBarProps) {
  const validRange = Boolean(startDate && endDate && startDate <= endDate);
  const { data, isError, isLoading } = useQuery({
    queryKey: queryKeys.data.coverage(symbol, venue),
    queryFn: () => dataApi.getCoverage(symbol, venue),
    enabled: Boolean(symbol) && validRange,
    staleTime: 30_000,
    retry: false,
  });

  let state: CoverageState;
  if (!validRange) {
    state = {
      kind: "warning",
      label: "Invalid date range",
      detail: "Select a valid UTC date range (Start must be on or before End).",
    };
  } else if (isLoading) {
    state = {
      kind: "loading",
      label: "Checking local data",
      detail: `Checking downloaded local data for ${symbol}…`,
    };
  } else if (isError || !data) {
    state = {
      kind: "warning",
      label: "Local data unavailable",
      detail:
        "Local data only — backtests need downloaded local data. Pick a downloaded instrument or open Download Data first.",
    };
  } else {
    const missing = missingLocalMonths(data.downloads, interval, startDate, endDate);
    const downloaded = data.downloads
      .map((d) => `${d.interval}: ${d.months.length} month${d.months.length === 1 ? "" : "s"}`)
      .join(" · ");
    if (missing.length > 0) {
      state = {
        kind: "warning",
        label: `Missing local data (${missing.length} mo)`,
        detail: `Missing local data for ${missing.join(", ")} (${data.venue_symbol}) — open Download Data first. Backtests never use live data.`,
        downloaded: downloaded || undefined,
      };
    } else {
      state = {
        kind: "ready",
        label: "Local data ready",
        detail: `Local data ready for ${data.venue_symbol} ${interval} (${startDate} → ${endDate})`,
        downloaded,
      };
    }
  }

  if (compact) {
    const toneClass =
      state.kind === "ready"
        ? "border-success/40 bg-success/10 text-success"
        : state.kind === "warning"
          ? "border-warning/40 bg-warning/10 text-warning"
          : "border-border bg-secondary/40 text-muted-foreground";
    return (
      <Tooltip>
        <TooltipTrigger asChild>
          <span
            tabIndex={0}
            role="status"
            aria-label={state.label}
            data-testid="coverage-bar"
            className={cn(
              "inline-flex h-7 w-7 shrink-0 cursor-help items-center justify-center rounded-sm border focus:outline-none focus:ring-1 focus:ring-ring",
              toneClass,
            )}
          >
            {state.kind === "ready" ? (
              <CheckCircle2 className="h-3.5 w-3.5" />
            ) : state.kind === "warning" ? (
              <TriangleAlert className="h-3.5 w-3.5" />
            ) : (
              <Loader2 className="h-3.5 w-3.5 animate-spin" />
            )}
          </span>
        </TooltipTrigger>
        <TooltipContent side="bottom" align="end" className="max-w-xs space-y-1 text-xs">
          <div className={cn("font-medium", state.kind === "ready" ? "text-success" : state.kind === "warning" ? "text-warning" : "text-foreground")}>
            {state.detail}
          </div>
          {state.kind !== "loading" && state.downloaded && (
            <div className="text-2xs text-muted-foreground">On disk — {state.downloaded}</div>
          )}
        </TooltipContent>
      </Tooltip>
    );
  }

  if (state.kind === "loading") return null;

  return (
    <div
      className={cn(
        "flex flex-wrap items-center gap-1.5 rounded-sm border px-2.5 py-1.5 text-xs",
        state.kind === "ready"
          ? "border-success/40 bg-success/10 text-success"
          : "border-warning/40 bg-warning/10 text-warning",
      )}
      data-testid="coverage-bar"
    >
      {state.kind === "ready" ? (
        <CheckCircle2 className="h-3.5 w-3.5 shrink-0" />
      ) : (
        <TriangleAlert className="h-3.5 w-3.5 shrink-0" />
      )}
      <span>{state.detail}</span>
      {state.downloaded && <span className="text-muted-foreground">On disk — {state.downloaded}</span>}
    </div>
  );
}
