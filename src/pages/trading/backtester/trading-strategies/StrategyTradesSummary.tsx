import { Table, TableBody, TableCell, TableHead, TableHeader, TableRow } from "@/components/ui/table";
import { cn, formatCurrency } from "@/lib/utils";
import type { BacktestArtifactsDto, BacktestTradeDto } from "../../../../services/api/backtestClient.ts";
import { formatTradePrice } from "./strategyHelpers.ts";

interface StrategyTradesSummaryProps {
  artifacts: BacktestArtifactsDto;
  onSelectTrade: (trade: BacktestTradeDto) => void;
}

function fmtPct(v: unknown, digits = 2, signed = false): string {
  if (typeof v !== "number" || !Number.isFinite(v)) return "—";
  const prefix = signed && v >= 0 ? "+" : "";
  return `${prefix}${v.toFixed(digits)}%`;
}

function fmtFixed(v: unknown, digits = 2): string {
  return typeof v === "number" && Number.isFinite(v) ? v.toFixed(digits) : "—";
}

/** Compact metrics strip + clickable artifacts.trades table for jumping chart preview to fills. */
export function StrategyTradesSummary({ artifacts, onSelectTrade }: StrategyTradesSummaryProps) {
  const metrics = artifacts.metrics as Partial<BacktestArtifactsDto["metrics"]> | undefined;
  const trades = artifacts.trades ?? [];
  const ret = metrics?.total_return_pct;
  const isPositive = typeof ret === "number" && Number.isFinite(ret) ? ret >= 0 : true;
  const equity = metrics?.final_equity;

  return (
    <>
      <div className="grid grid-cols-3 gap-1.5 sm:grid-cols-6 shrink-0">
        <div className="rounded-sm border border-border bg-secondary/30 px-2 py-1">
          <div className="text-2xs uppercase text-muted-foreground">Return</div>
          <div className={cn("font-mono text-xs font-semibold", typeof ret === "number" && Number.isFinite(ret) ? (isPositive ? "text-buy" : "text-sell") : "text-muted-foreground")}>
            {fmtPct(ret, 2, true)}
          </div>
        </div>
        <div className="rounded-sm border border-border bg-secondary/30 px-2 py-1">
          <div className="text-2xs uppercase text-muted-foreground">Equity</div>
          <div className="font-mono text-xs font-semibold text-foreground">
            {typeof equity === "number" && Number.isFinite(equity) ? formatCurrency(equity) : "—"}
          </div>
        </div>
        <div className="rounded-sm border border-border bg-secondary/30 px-2 py-1">
          <div className="text-2xs uppercase text-muted-foreground">Sharpe</div>
          <div className="font-mono text-xs font-semibold text-foreground">{fmtFixed(metrics?.sharpe_ratio, 2)}</div>
        </div>
        <div className="rounded-sm border border-border bg-secondary/30 px-2 py-1">
          <div className="text-2xs uppercase text-muted-foreground">Max DD</div>
          <div className="font-mono text-xs font-semibold text-sell">
            {typeof metrics?.max_drawdown_pct === "number" && Number.isFinite(metrics.max_drawdown_pct)
              ? `-${metrics.max_drawdown_pct.toFixed(2)}%`
              : "—"}
          </div>
        </div>
        <div className="rounded-sm border border-border bg-secondary/30 px-2 py-1">
          <div className="text-2xs uppercase text-muted-foreground">Win Rate</div>
          <div className="font-mono text-xs font-semibold text-foreground">{fmtPct(metrics?.win_rate_pct, 1)}</div>
        </div>
        <div className="rounded-sm border border-border bg-secondary/30 px-2 py-1">
          <div className="text-2xs uppercase text-muted-foreground">Trades</div>
          <div className="font-mono text-xs font-semibold text-foreground">{trades.length}</div>
        </div>
      </div>

      {trades.length > 0 && (
        <div className="min-h-24 flex-1 overflow-auto rounded-sm border border-border">
          <Table className="text-left">
            <TableHeader className="sticky top-0 z-10 bg-card">
              <TableRow>
                <TableHead>Time (UTC)</TableHead>
                <TableHead>Side</TableHead>
                <TableHead>Source</TableHead>
                <TableHead className="text-right">Price</TableHead>
                <TableHead className="text-right">Qty</TableHead>
                <TableHead className="text-right">PnL</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody className="font-mono">
              {trades.map((t) => {
                const pnl = Number(t.realized_pnl);
                const qty = Number(t.qty);
                return (
                  <TableRow
                    key={t.fill_id}
                    onClick={() => onSelectTrade(t)}
                    className="cursor-pointer"
                    title="Click to jump chart preview to this trade"
                  >
                    <TableCell className="text-muted-foreground whitespace-nowrap">
                      {t.time.slice(0, 16).replace("T", " ")}
                    </TableCell>
                    <TableCell className={cn("font-semibold whitespace-nowrap", t.side === "BUY" ? "text-buy" : "text-sell")}>
                      {t.side}
                      {t.is_close ? " (close)" : ""}
                    </TableCell>
                    <TableCell className="text-muted-foreground">{t.source}</TableCell>
                    <TableCell className="text-right">{formatTradePrice(t.fill_price)}</TableCell>
                    <TableCell className="text-right">{Number.isFinite(qty) ? qty.toFixed(5) : t.qty}</TableCell>
                    <TableCell
                      className={cn(
                        "text-right",
                        !t.is_close || !Number.isFinite(pnl)
                          ? "text-muted-foreground"
                          : pnl >= 0
                            ? "text-buy"
                            : "text-sell",
                      )}
                    >
                      {!t.is_close || !Number.isFinite(pnl) ? "—" : pnl.toFixed(2)}
                    </TableCell>
                  </TableRow>
                );
              })}
            </TableBody>
          </Table>
        </div>
      )}
    </>
  );
}
