import { useCallback, useEffect, useRef, useState } from "react";
import { AlertOctagon, Clock, Database, RefreshCw, ShieldAlert } from "lucide-react";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  DEFAULT_LIVE_ACCOUNT_ID,
  liveApi,
  type BrokerCredentialDto,
  type FuturesStatusDto,
  type LiveOrderDto,
  type LiveStrategyRunDto,
  type RiskGuardConfigDto,
} from "../../../services/api/liveClient.ts";
import { toast } from "../../../services/toast.ts";
import { LiveNodesCard } from "./LiveNodesCard.tsx";

interface LiveRiskOpsTabProps {
  selectedSymbol: string;
}

function parseFinite(raw: string, fallback: number): number {
  const trimmed = raw.trim();
  if (!trimmed) return fallback;
  const n = Number(trimmed);
  return Number.isFinite(n) ? n : fallback;
}

export function LiveRiskOpsTab({ selectedSymbol }: LiveRiskOpsTabProps) {
  const [risk, setRisk] = useState<RiskGuardConfigDto | null>(null);
  const [maxOrder, setMaxOrder] = useState("10000");
  const [maxPos, setMaxPos] = useState("25000");
  const [ddPct, setDdPct] = useState("5.0");
  const [whitelist, setWhitelist] = useState("");
  const [riskDirty, setRiskDirty] = useState(false);
  const [creds, setCreds] = useState<BrokerCredentialDto[]>([]);
  const [orders, setOrders] = useState<LiveOrderDto[]>([]);
  const [runs, setRuns] = useState<LiveStrategyRunDto[]>([]);
  const [futuresStatus, setFuturesStatus] = useState<FuturesStatusDto | null>(null);
  const [busy, setBusy] = useState(false);

  const selectedSymRef = useRef(selectedSymbol);
  selectedSymRef.current = selectedSymbol;
  const dirtyRef = useRef(riskDirty);
  dirtyRef.current = riskDirty;

  const liveAccountId =
    runs.find((r) => r.status === "starting" || r.status === "running")?.account_id ??
    runs[0]?.account_id ??
    DEFAULT_LIVE_ACCOUNT_ID;
  const accountIdRef = useRef(liveAccountId);
  accountIdRef.current = liveAccountId;

  const loadAll = useCallback(async (forceRiskSync = false) => {
    const sym = selectedSymRef.current;
    const aid = accountIdRef.current;
    const [rRes, cRes, oRes, fRes, sRes] = await Promise.allSettled([
      liveApi.getRiskConfig(aid),
      liveApi.listCredentials(),
      liveApi.listLiveOrders(aid),
      liveApi.getFuturesStatus(sym),
      liveApi.listLiveStrategies(),
    ]);
    if (rRes.status === "fulfilled") {
      const r = rRes.value;
      setRisk(r);
      if (forceRiskSync || !dirtyRef.current) {
        setMaxOrder(String(r.max_order_notional));
        setMaxPos(String(r.max_position_notional));
        setDdPct(String(r.daily_drawdown_limit_pct));
        setWhitelist(r.symbol_whitelist.join(", "));
      }
    }
    if (cRes.status === "fulfilled") setCreds(cRes.value);
    if (oRes.status === "fulfilled") setOrders(oRes.value);
    if (fRes.status === "fulfilled") setFuturesStatus(fRes.value);
    if (sRes.status === "fulfilled") setRuns(sRes.value);
  }, []);

  useEffect(() => {
    void loadAll();
  }, [selectedSymbol, loadAll]);

  useEffect(() => {
    setRiskDirty(false);
    void loadAll(true);
  }, [liveAccountId, loadAll]);

  const hasActiveRun = runs.some(
    (r) => r.status === "starting" || r.status === "running" || r.status === "stopping",
  );
  useEffect(() => {
    if (!hasActiveRun) return;
    const id = window.setInterval(() => void loadAll(), 3000);
    return () => window.clearInterval(id);
  }, [hasActiveRun, loadAll]);

  const activeRun =
    runs.find((r) => r.status === "starting" || r.status === "running") ?? runs[0];
  const futuresCred = creds.find((c) => c.venue === "binance_futures");
  const targetVenue = activeRun?.venue ?? "binance_futures";
  const activeCred = creds.find((c) => c.venue === targetVenue);
  const isTestnet = String(activeRun?.params?.environment ?? "DEMO").toUpperCase() !== "LIVE";
  const hasFuturesCred = Boolean(futuresCred);
  const normSym = selectedSymbol.toUpperCase();
  const isCryptoUsd =
    (normSym.endsWith("USDT") || normSym.endsWith("USD")) &&
    !normSym.startsWith("EUR") &&
    !normSym.startsWith("GBP");
  const futuresVenueSym = normSym.endsWith("USDT") ? normSym : `${normSym}T`;

  const handleSaveRisk = async (killActive = risk?.kill_switch_active ?? false) => {
    setBusy(true);
    try {
      const updated = await liveApi.updateRiskConfig({
        account_id: liveAccountId,
        max_order_notional: parseFinite(maxOrder, 10000),
        max_position_notional: parseFinite(maxPos, 25000),
        daily_drawdown_limit_pct: parseFinite(ddPct, 5),
        symbol_whitelist: whitelist
          .split(",")
          .map((s) => s.trim().toUpperCase())
          .filter(Boolean),
        kill_switch_active: killActive,
      });
      setRisk(updated);
      setRiskDirty(false);
      toast.success("Risk Guard", "Saved live limits (built-in strategies enforced in live mode)");
    } catch (e) {
      toast.error("Risk Save Failed", e instanceof Error ? e.message : "Error");
    } finally {
      setBusy(false);
    }
  };

  const handleKillAll = async () => {
    setBusy(true);
    try {
      const syms = Array.from(
        new Set(
          [selectedSymbol, ...orders.map((o) => o.venue_symbol), ...(risk?.symbol_whitelist ?? [])].filter(
            Boolean,
          ),
        ),
      );
      const res = await liveApi.killAll({
        account_id: liveAccountId,
        credential_id: activeCred?.id,
        symbols: syms,
        testnet: isTestnet,
      });
      toast.warning(
        "Kill-All Engaged",
        `Kill switch active on ${liveAccountId.slice(-4)} (${res.local_records_canceled} orders halted)`,
      );
      await loadAll(true);
    } catch (e) {
      toast.error("Kill-All Failed", e instanceof Error ? e.message : "Error");
    } finally {
      setBusy(false);
    }
  };

  const handleClockCheck = async () => {
    try {
      const venue = hasFuturesCred ? "binance_futures" : "binance_spot";
      const res = await liveApi.clockCheck(venue, true);
      toast.success("Clock Synced", `Drift ${res.drift_ms}ms vs Binance Testnet (${venue})`);
    } catch (e) {
      toast.error("Clock Check Failed", e instanceof Error ? e.message : "Error");
    }
  };

  const handleIngestFutures = async () => {
    setBusy(true);
    try {
      const res = await liveApi.ingestFutures(selectedSymbol, "1h");
      toast.success(
        "Futures Data Ready",
        `${res.venue_symbol}: ${res.funding_rows} funding rows, ${res.mark_rows} mark bars, ${res.bracket_tiers} tiers`,
      );
      await loadAll();
    } catch (e) {
      toast.error("Futures Ingest Failed", e instanceof Error ? e.message : "Error");
    } finally {
      setBusy(false);
    }
  };

  return (
    <div className="space-y-2.5 text-xs">
      <Card className="p-2.5 flex flex-wrap items-end gap-2 bg-card border-border">
        <div className="space-y-1">
          <label className="text-2xs uppercase text-muted-foreground block">Max Order $</label>
          <Input type="number" value={maxOrder} onChange={(e) => { setMaxOrder(e.target.value); setRiskDirty(true); }} className="w-24 font-mono" />
        </div>
        <div className="space-y-1">
          <label className="text-2xs uppercase text-muted-foreground block">Max Pos $</label>
          <Input type="number" value={maxPos} onChange={(e) => { setMaxPos(e.target.value); setRiskDirty(true); }} className="w-24 font-mono" />
        </div>
        <div className="space-y-1">
          <label className="text-2xs uppercase text-muted-foreground block">Daily DD %</label>
          <Input type="number" value={ddPct} onChange={(e) => { setDdPct(e.target.value); setRiskDirty(true); }} className="w-16 font-mono" />
        </div>
        <div className="space-y-1 flex-1 min-w-[140px]">
          <label className="text-2xs uppercase text-muted-foreground block">
            Symbol Whitelist (empty = all)
          </label>
          <Input value={whitelist} onChange={(e) => { setWhitelist(e.target.value); setRiskDirty(true); }} placeholder="BTCUSDT, ETHUSDT" className="w-full font-mono" />
        </div>
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => void handleSaveRisk()} className="h-7">
          Save Risk
        </Button>
        {risk?.kill_switch_active ? (
          <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleSaveRisk(false)} className="h-7">
            Reset Kill Switch
          </Button>
        ) : (
          <Button size="sm" variant="destructive" disabled={busy} onClick={() => void handleKillAll()} className="h-7 gap-1">
            <AlertOctagon className="h-3 w-3" />
            Kill-All Stop
          </Button>
        )}
      </Card>

      <div className="flex flex-wrap items-center gap-2 text-xs">
        <span className="inline-flex items-center gap-1 px-2 py-1 rounded-sm bg-secondary text-muted-foreground">
          <ShieldAlert className="h-3 w-3 text-warning" />
          Live Lock: Built-in scripts only
        </span>
        <span className="px-2 py-1 rounded-sm bg-secondary font-mono">
          {futuresStatus?.ready
            ? `${futuresStatus.symbol} Futures Data Ready`
            : `${futuresStatus?.symbol ?? selectedSymbol} Futures Data Missing`}
        </span>
        <Button size="sm" variant="outline" disabled={busy} onClick={() => void handleIngestFutures()} className="h-6 px-2 text-xs gap-1">
          <Database className="h-3 w-3" />
          Ingest USDⓈ-M Funding/Mark
        </Button>
        <Button size="sm" variant="outline" onClick={() => void handleClockCheck()} className="h-6 px-2 text-xs gap-1">
          <Clock className="h-3 w-3" />
          Clock Sync
        </Button>
        {activeCred && (
          <Button
            size="sm"
            variant="outline"
            onClick={() =>
              void liveApi
                .reconcileOrders(activeCred.id, isTestnet, liveAccountId)
                .then(() => loadAll())
                .catch((e: unknown) =>
                  toast.error("Reconcile Failed", e instanceof Error ? e.message : "Error"),
                )
            }
            className="h-6 px-2 text-xs gap-1"
          >
            <RefreshCw className="h-3 w-3" />
            Reconcile ({orders.filter((o) => o.state === "unknown").length} unknown)
          </Button>
        )}
      </div>

      <LiveNodesCard
        runs={runs}
        busy={busy}
        canStart={hasFuturesCred && isCryptoUsd}
        onStart={() =>
          void liveApi
            .startLiveStrategy({
              account_id: liveAccountId,
              script_id: "sma_crossover",
              venue: "binance_futures",
              venue_symbol: futuresVenueSym,
              initial_cash: 10000,
              params: { environment: "DEMO", interval: "1h" },
            })
            .then(() => loadAll())
            .catch((e: unknown) =>
              toast.error("Start Failed", e instanceof Error ? e.message : "Error"),
            )
        }
        onStop={(runId) =>
          void liveApi
            .stopLiveStrategy(runId)
            .then(() => loadAll())
            .catch((e: unknown) =>
              toast.error("Stop Failed", e instanceof Error ? e.message : "Error"),
            )
        }
      />
    </div>
  );
}
