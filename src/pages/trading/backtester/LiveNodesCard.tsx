import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import type { LiveStrategyRunDto } from "../../../services/api/liveClient.ts";

interface LiveNodesCardProps {
  runs: LiveStrategyRunDto[];
  busy: boolean;
  canStart: boolean;
  onStart: () => void;
  onStop: (runId: string) => void;
}

export function LiveNodesCard({ runs, busy, canStart, onStart, onStop }: LiveNodesCardProps) {
  const activeRuns = runs.filter(
    (r) => r.status === "starting" || r.status === "running" || r.status === "stopping",
  );
  const displayRuns = activeRuns.length > 0 ? activeRuns : runs.slice(0, 1);

  return (
    <Card className="p-2.5 space-y-2 bg-card border-border">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="text-2xs uppercase text-muted-foreground">
          Nautilus Live Node (DEMO / Built-in Only)
        </div>
        <Button size="sm" variant="outline" disabled={busy || !canStart} onClick={onStart} className="h-6 px-2 text-xs">
          Start DEMO Node
        </Button>
      </div>
      {displayRuns.length === 0 ? (
        <div className="font-mono text-xs text-muted-foreground">No active live strategy run</div>
      ) : (
        <div className="space-y-1.5">
          {displayRuns.map((run) => {
            const canStop = run.status === "starting" || run.status === "running";
            return (
              <div key={run.id} className="flex flex-wrap items-center justify-between gap-2 font-mono text-xs">
                <span>
                  {run.script_id} • {run.venue_symbol} • {run.status}
                  {run.error_message ? ` (${run.error_message})` : ""}
                </span>
                {canStop && (
                  <Button
                    size="sm"
                    variant="destructive"
                    disabled={busy}
                    onClick={() => onStop(run.id)}
                    className="h-6 px-2 text-xs"
                  >
                    Stop Node
                  </Button>
                )}
              </div>
            );
          })}
        </div>
      )}
    </Card>
  );
}
