import type {
  ApiFailuresResponse,
  BalancesResponse,
  CacheHitItem,
  ClaudeCodeInfo,
  CacheHitStatsResponse,
  CacheSettingsResponse,
  LatencyGroupBy,
  LatencyResponse,
  ModelGroupBy,
  PaginatedResponse,
  ProviderModels,
  RecentTracesResponse,
  SpeedResponse,
  StatsResponse,
  TraceDetail,
  TraceListItem,
  TraceSearchResponse,
} from "./types";

const BASE = "/api/traces";

function qs(params: Record<string, string | number | undefined>): string {
  const entries = Object.entries(params).filter(
    ([, v]) => v !== undefined && v !== ""
  );
  if (entries.length === 0) return "";
  return "?" + new URLSearchParams(entries.map(([k, v]) => [k, String(v)])).toString();
}

export async function fetchProviders(): Promise<ProviderModels> {
  const res = await fetch(`${BASE}/providers`);
  if (!res.ok) return { providers: {} };
  return res.json();
}

export async function fetchStats(
  params: {
    since?: string;
    until?: string;
    group_by?: ModelGroupBy;
    ok_only?: string;
    by_effort?: string;
  },
  signal?: AbortSignal
): Promise<StatsResponse | null> {
  const res = await fetch(`${BASE}/stats${qs(params)}`, { signal });
  if (!res.ok) return null;
  return res.json();
}

export async function fetchRecentTraces(
  signal?: AbortSignal
): Promise<RecentTracesResponse | null> {
  const res = await fetch(`${BASE}/recent`, { cache: "no-store", signal });
  if (!res.ok) return null;
  return res.json();
}

export async function fetchLatency(
  params: {
    since?: string;
    until?: string;
    ok_only?: string;
    group_by?: LatencyGroupBy;
    by_effort?: string;
    effort?: string;
    by_reasoning?: string;
    reasoning?: string;
  },
  signal?: AbortSignal
): Promise<LatencyResponse | null> {
  const res = await fetch(`${BASE}/latency${qs(params)}`, { signal });
  if (!res.ok) return null;
  return res.json();
}

export async function fetchSpeed(
  params: {
    since?: string;
    until?: string;
    by_effort?: string;
    effort?: string;
    reasoning?: string;
  },
  signal?: AbortSignal
): Promise<SpeedResponse | null> {
  const res = await fetch(`${BASE}/speed${qs(params)}`, { signal });
  if (!res.ok) return null;
  return res.json();
}

export async function fetchTraces(params: {
  limit?: number;
  offset?: number;
  provider?: string;
  model?: string;
  status_filter?: string;
  since?: string;
  until?: string;
  exclude_embeddings?: string;
  sort?: string;
  order?: string;
}): Promise<PaginatedResponse<TraceListItem>> {
  const res = await fetch(`${BASE}${qs(params)}`);
  if (!res.ok) return { items: [], total: 0, limit: 0, offset: 0 };
  return res.json();
}

/** Traces matching *q*, best first, or `{ error }` with the server's message; rejects on a network failure or when *signal* aborts. */
export async function searchTraces(
  params: {
    q: string;
    limit?: number;
    offset?: number;
    provider?: string;
    model?: string;
    status_filter?: string;
    since?: string;
    until?: string;
    exclude_embeddings?: string;
  },
  signal?: AbortSignal
): Promise<TraceSearchResponse | { error: string }> {
  const res = await fetch(`${BASE}/search${qs(params)}`, { cache: "no-store", signal });
  const body = await res.json().catch(() => null);
  if (!res.ok || body === null) return { error: body?.error ?? `Request failed (${res.status})` };
  return body;
}

export async function fetchTrace(id: number): Promise<TraceDetail> {
  const res = await fetch(`${BASE}/${id}`);
  if (!res.ok) throw new Error(`Trace ${id} not found`);
  return res.json();
}

export async function fetchCacheHits(params: {
  limit?: number;
  offset?: number;
  provider?: string;
  model?: string;
  cache_type?: string;
  since?: string;
  until?: string;
}): Promise<PaginatedResponse<CacheHitItem>> {
  const res = await fetch(`${BASE}/cache-hits${qs(params)}`);
  if (!res.ok) return { items: [], total: 0, limit: 0, offset: 0 };
  return res.json();
}

export async function fetchCacheHitStats(
  params: {
    since?: string;
    until?: string;
    group_by?: ModelGroupBy;
  },
  signal?: AbortSignal
): Promise<CacheHitStatsResponse | null> {
  const res = await fetch(`${BASE}/cache-hits/stats${qs(params)}`, { signal });
  if (!res.ok) return null;
  return res.json();
}

export async function fetchFailures(
  params: {
    since?: string;
    until?: string;
  },
  signal?: AbortSignal
): Promise<ApiFailuresResponse | null> {
  const res = await fetch(`${BASE}/failures${qs(params)}`, { signal });
  if (!res.ok) return null;
  return res.json();
}

// --- Claude Code (settings shared with the proxy) ---

const CLAUDE_CODE = "/api/claude-code";

/** The response, or `{ error }` with the server's message. */
async function claudeCodeResult(res: Response): Promise<ClaudeCodeInfo | { error: string }> {
  const body = await res.json().catch(() => null);
  if (!res.ok) return { error: body?.error ?? `Request failed (${res.status})` };
  return body as ClaudeCodeInfo;
}

export async function fetchClaudeCode(): Promise<ClaudeCodeInfo | { error: string }> {
  return claudeCodeResult(await fetch(CLAUDE_CODE, { cache: "no-store" }));
}

export async function saveClaudeCodeToken(token: string): Promise<ClaudeCodeInfo | { error: string }> {
  return claudeCodeResult(
    await fetch(CLAUDE_CODE, {
      method: "PUT",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ token }),
    })
  );
}

export async function deleteClaudeCodeToken(): Promise<ClaudeCodeInfo | { error: string }> {
  return claudeCodeResult(await fetch(CLAUDE_CODE, { method: "DELETE" }));
}

/** null when the route answers with an error; rejects on a network failure or when *signal* aborts. */
export async function fetchCacheSettings(
  params: { since?: string },
  signal?: AbortSignal
): Promise<CacheSettingsResponse | null> {
  const res = await fetch(`/api/cache-settings${qs(params)}`, { cache: "no-store", signal });
  if (!res.ok) return null;
  return res.json();
}

/** The balances, or `{ error }` with the server's message; rejects on a network failure. */
export async function fetchBalances(): Promise<BalancesResponse | { error: string }> {
  const res = await fetch("/api/balances", { cache: "no-store" });
  const body = await res.json().catch(() => null);
  if (!res.ok || body === null) return { error: body?.error ?? `Request failed (${res.status})` };
  return body;
}
