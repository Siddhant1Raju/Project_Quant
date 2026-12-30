import { Code2, Globe, PieChart, ShieldAlert, TrendingUp } from "lucide-react";
import { Tabs, TabsList, TabsTrigger } from "@/components/ui/tabs";

export type BacktesterSubTab = "strategy" | "strategies" | "frontier" | "live" | "multi_asset";

const SIDEBAR_TAB_CLASS =
  "h-8 w-full justify-start gap-2 rounded-sm px-2.5 text-left text-xs shrink-0 data-[state=active]:bg-secondary data-[state=active]:text-secondary-foreground data-[state=active]:shadow-none text-muted-foreground hover:bg-accent-soft hover:text-foreground";

interface BacktesterSidebarProps {
  value: BacktesterSubTab;
  onChange: (next: BacktesterSubTab) => void;
}

/** Internal vertical section navigation for the Backtester workspace. */
export function BacktesterSidebar({ value, onChange }: BacktesterSidebarProps) {
  return (
    <aside className="w-full shrink-0 border-b border-border p-2 overflow-y-auto md:w-52 md:border-b-0 md:border-r">
      <Tabs
        orientation="vertical"
        value={value}
        onValueChange={(v) => onChange(v as BacktesterSubTab)}
      >
        <TabsList className="flex h-auto w-full flex-col items-stretch gap-0.5 bg-transparent p-0">
          <TabsTrigger value="strategies" className={SIDEBAR_TAB_CLASS}>
            <Code2 className="h-3.5 w-3.5 shrink-0" />
            Trading Strategies
          </TabsTrigger>
          <TabsTrigger value="strategy" className={SIDEBAR_TAB_CLASS}>
            <TrendingUp className="h-3.5 w-3.5 shrink-0" />
            Monte Carlo Simulation
          </TabsTrigger>
          <TabsTrigger value="frontier" className={SIDEBAR_TAB_CLASS}>
            <PieChart className="h-3.5 w-3.5 shrink-0" />
            Efficient Frontier
          </TabsTrigger>
          <TabsTrigger value="live" className={SIDEBAR_TAB_CLASS}>
            <ShieldAlert className="h-3.5 w-3.5 shrink-0" />
            Futures & Risk Guard
          </TabsTrigger>
          <TabsTrigger value="multi_asset" className={SIDEBAR_TAB_CLASS}>
            <Globe className="h-3.5 w-3.5 shrink-0" />
            Multi-Asset & MT5
          </TabsTrigger>
        </TabsList>
      </Tabs>
    </aside>
  );
}
