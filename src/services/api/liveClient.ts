import { request } from "./request";

export const DEFAULT_LIVE_ACCOUNT_ID = "00000000-0000-0000-0000-000000000002";

export interface RiskGuardConfigDto {
  account_id: string;
  max_order_notional: number;
  max_position_notional: number;
  daily_drawdown_limit_pct: number;
  symbol_whitelist: string[];
  kill_switch_active: boolean;
  allow_custom_scripts_live: boolean;
}

export interface BrokerCredentialDto {
  id: string;
  venue: "binance_spot" | "binance_futures";
  label: string;
  key_id: string;
  masked_key: string;
}

export interface LiveOrderDto {
  id: string;
  venue: string;
  venue_symbol: string;
  client_order_id: string;
  exchange_order_id: string | null;
  side: string;
  requested_qty: number;
  executed_qty: number;
  avg_fill_price: number | null;
  state: "placed" | "unknown" | "reconciled" | "canceled";
  last_error: string | null;
  updated_at: string;
}

export interface FuturesStatusDto {
  symbol: string;
  ready: boolean;
  detail?: string;
}

export interface LiveStrategyRunDto {
  id: string;
  account_id: string;
  script_id: string;
  strategy_class: string;
  venue: string;
  venue_symbol: string;
  params: Record<string, unknown>;
  status: "starting" | "running" | "stopping" | "stopped" | "failed";
  node_instance_id: string | null;
  error_message: string | null;
  started_at: string | null;
  stopped_at: string | null;
  created_at: string;
}

export const liveApi = {
  getRiskConfig: (accountId?: string) =>
    request<RiskGuardConfigDto>(
      `/live/risk-config${accountId ? `?account_id=${encodeURIComponent(accountId)}` : ""}`,
    ),

  updateRiskConfig: (body: Omit<RiskGuardConfigDto, "allow_custom_scripts_live">) =>
    request<RiskGuardConfigDto>("/live/risk-config", {
      method: "PUT",
      body: JSON.stringify(body),
    }),

  killAll: (body: { account_id: string }) =>
    request<{ kill_switch_active: boolean; node_notified: boolean; local_records_canceled: number }>(
      "/live/kill-all",
      { method: "POST", body: JSON.stringify(body) },
    ),

  listCredentials: () => request<BrokerCredentialDto[]>("/live/credentials"),

  storeCredential: (body: {
    venue: "binance_spot" | "binance_futures";
    label: string;
    api_key: string;
    api_secret: string;
  }) =>
    request<BrokerCredentialDto>("/live/credentials", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  deleteCredential: (id: string) =>
    request<{ deleted: boolean }>(`/live/credentials/${encodeURIComponent(id)}`, { method: "DELETE" }),

  listLiveOrders: (accountId?: string) =>
    request<LiveOrderDto[]>(
      `/live/orders${accountId ? `?account_id=${encodeURIComponent(accountId)}` : ""}`,
    ),

  getFuturesStatus: (symbol: string) =>
    request<FuturesStatusDto>(`/futures/status?symbol=${encodeURIComponent(symbol)}`),

  ingestFutures: (symbol: string, interval = "1h") =>
    request<{ venue_symbol: string; funding_rows: number; mark_rows: number; premium_rows: number; bracket_tiers: number }>(
      "/futures/ingest",
      { method: "POST", body: JSON.stringify({ symbol, interval }) },
    ),

  listLiveStrategies: () => request<LiveStrategyRunDto[]>("/live/strategy"),

  startLiveStrategy: (body: {
    account_id?: string;
    script_id: string;
    venue: "binance_spot" | "binance_futures";
    venue_symbol: string;
    initial_cash?: number;
    params?: Record<string, unknown>;
  }) =>
    request<LiveStrategyRunDto>("/live/strategy", {
      method: "POST",
      body: JSON.stringify(body),
    }),

  stopLiveStrategy: (runId: string) =>
    request<{ id: string; status: string }>(`/live/strategy/${encodeURIComponent(runId)}/stop`, {
      method: "POST",
    }),
};
