export interface TraceListItem {
  id: number;
  request_id: string;
  created_at: string | null;
  provider: string;
  model: string;
  status_code: number | null;
  latency_ms: number | null;
  error: string | null;
  has_request: boolean;
  has_response: boolean;
}

export interface TraceDetail extends TraceListItem {
  idempotency_key: string | null;
  cache_key: string | null;
  request_json: unknown;
  response_json: unknown;
}

export interface PaginatedResponse<T> {
  items: T[];
  total: number;
  limit: number;
  offset: number;
}

export interface TraceSearchItem extends TraceListItem {
  /** The best matching passage, its matches between MATCH_START and MATCH_END (search-markers.ts) */
  snippet: string;
}

export interface TraceSearchResponse extends PaginatedResponse<TraceSearchItem> {
  /** Progress while the search index is catching up, so traces may be missing from the results; null once complete */
  indexing: { indexed: number; total: number } | null;
}

export interface ProviderModels {
  providers: Record<string, string[]>;
}

export type ModelGroupBy = "model_out" | "model_in";

export interface ProviderModelStat {
  provider: string;
  /** null for a REST upstream, or when grouped by model_out */
  model: string | null;
  /** Response model (falling back via modal reported model / requested model for LLM traces without one; Brave endpoint when grouped by model_out; null for REST upstreams) */
  model_out: string | null;
  /** As requested: the effort sent, "off" when reasoning was switched off without one, the model's own default when neither was sent and it is known (MODEL_DEFAULTS in model-defaults.ts), else "default"; null for embeddings and the pass-throughs, or when not split by effort */
  effort: string | null;
  traces: number;
  avg_ms: number;
  ok: number;
  errors: number;
  tok_in: number;
  tok_out: number;
  tok_total: number;
  tok_think: number;
  /** Prompt tokens read from the provider's cache (usage.prompt_tokens_details.cached_tokens) */
  tok_cached_in: number;
  /** Prompt tokens written to the provider's cache (usage.prompt_tokens_details.cache_write_tokens) */
  tok_cached_out: number;
  /** A decision model (/v1/systemone): it answers with probabilities, so there are no output tokens to count */
  decision_only: boolean;
  /** USD: as charged (OpenRouter/Perplexity usage.cost), estimated from models.dev rates, or Brave's per-call price; null when unpriced */
  cost: number | null;
  cost_source: "reported" | "partial" | "estimated" | "per_call" | "free" | null;
}

export interface StatsTotals {
  traces: number;
  avg_ms: number;
  ok: number;
  errors: number;
  tok_in: number;
  tok_out: number;
  tok_total: number;
  tok_think: number;
  /** Prompt tokens read from the provider's cache (usage.prompt_tokens_details.cached_tokens) */
  tok_cached_in: number;
  /** Prompt tokens written to the provider's cache (usage.prompt_tokens_details.cache_write_tokens) */
  tok_cached_out: number;
}

export interface ProviderStat {
  provider: string;
  traces: number;
  avg_ms: number;
  tok_in: number;
  tok_out: number;
  tok_total: number;
}

export interface StatsResponse {
  group_by: ModelGroupBy;
  ok_only: boolean;
  by_effort: boolean;
  by_provider_model: ProviderModelStat[];
  by_provider: ProviderStat[];
  totals: StatsTotals;
}

// One request on the latency page: [trace id, epoch ms, latency ms, status code, model (out)]
export type LatencyPoint = [number, number, number, number | null, string | null];

export type LatencyGroupBy = "model_out" | "provider";

/** Whether responses report reasoning: "unknown" when they don't say */
export type ReasoningReported = "yes" | "no" | "unknown";

export interface LatencySeries {
  provider: string;
  /** Response model for LLM providers (with fallback for failures without one; null when grouped by provider), endpoint for Brave, first path segment for REST upstreams. */
  model: string | null;
  /** As in ProviderModelStat.effort; null when not split by effort */
  effort: string | null;
  /** null for embeddings and the pass-throughs, or when not split by reasoning */
  reasoning: ReasoningReported | null;
  n: number;
  // Latency in ms over every request in the window; stddev is the population one.
  mean: number;
  stddev: number;
  // Same order as LatencyResponse.percentiles
  percentiles: number[];
  points: LatencyPoint[];
}

export interface LatencyResponse {
  group_by: LatencyGroupBy;
  by_effort: boolean;
  /** The requested effort the series are limited to (values as in ProviderModelStat.effort); null for every request */
  effort: string | null;
  by_reasoning: boolean;
  /** The reasoning the series are limited to; null for every request */
  reasoning: string | null;
  percentiles: number[];
  series: LatencySeries[];
}

/** One request on the speed page: [trace id, epoch ms, tokens in, tokens out, latency ms, reasoning, effort level, model (out)] */
export type SpeedPoint = [number, number, number | null, number, number, ReasoningReported, string, string];

/** `latency = startup + per_token * tokens`, in ms, with a 95% range for the start-up time (llmproxy/speed.py) */
export interface SpeedLine {
  startup: number;
  startup_low: number;
  startup_high: number;
  per_token: number;
}

export interface SpeedFit {
  /** Only when longer output significantly takes longer; otherwise `omitted` says why not */
  line: SpeedLine | null;
  omitted: "too_few" | "same_length" | "not_significant" | null;
  p_value: number | null;
}

/** What the proxy's /stats/speed returns */
export interface SpeedFits {
  min_requests: number;
  all: SpeedFit;
  groups: SpeedFit[];
}

export interface SpeedSeries {
  /** null for every model together */
  provider: string | null;
  model: string | null;
  /** Effort level, as on the latency page; null when not split by effort */
  effort: string | null;
  n: number;
  /** null when the proxy could not be asked */
  fit: SpeedFit | null;
  points: SpeedPoint[];
}

export interface SpeedResponse {
  /** Over every model's requests; the page takes its points from the series. */
  all_fit: SpeedFit | null;
  /** null when the proxy could not be asked */
  min_requests: number | null;
  series: SpeedSeries[];
}

export interface CacheHitItem {
  id: number;
  created_at: string | null;
  provider: string;
  model: string;
  cache_type: string;
  cached_trace_id: number;
}

export interface CacheHitStat {
  provider: string;
  /** null for a REST upstream, or when grouped by model_out */
  model: string | null;
  /** Response model (falling back via modal reported model / requested model for LLM traces without one; Brave endpoint when grouped by model_out; null for REST upstreams) */
  model_out: string | null;
  traces: number;
  cache_hits: number;
  hit_pct: number;
}

export interface CacheHitStatsResponse {
  group_by: ModelGroupBy;
  items: CacheHitStat[];
}

export interface ApiFailureStat {
  provider: string;
  /** Model (out), resolved as in the stats table; Brave endpoint; a REST upstream's first path segment */
  model: string;
  status_code: number | null;
  count: number;
  last_seen: string | null;
  latest_trace_id: number;
  error: string | null;
}

export interface ApiFailuresResponse {
  items: ApiFailureStat[];
}

export interface ClaudeCodeWindow {
  status: string | null;
  utilization: number | null;
  resets_at: string | null;
}

export interface ClaudeCodeStatuslineWindow {
  utilization: number | null;
  resets_at: string | null;
  seen_at?: string;
  host?: string | null;
}

/** Pushed by Claude Code's `statusLine` hook (settings key `claude_code.statusline`). */
export interface ClaudeCodeStatusline {
  seen_at: string;
  host?: string | null;
  claude_code_version?: string | null;
  model?: string | null;
  windows: Record<string, ClaudeCodeStatuslineWindow>;
}

/** Written by the proxy after each Claude Code run (settings key `claude_code.status`). */
export interface ClaudeCodeStatus {
  updated_at?: string;
  claude_code_version?: string | null;
  api_key_source?: string | null;
  last_success_at?: string;
  last_request?: {
    at: string;
    request_id: string;
    model: string;
    ok: boolean;
    http_status: number;
    error: string | null;
  };
  rate_limit?: {
    status: string;
    type: string | null;
    resets_at: string | null;
    utilization: number | null;
    overage_status: string | null;
    windows: Record<string, ClaudeCodeWindow>;
    seen_at: string;
  };
}

export interface ClaudeCodeTokenBucket {
  bucket_start: string;
  tok_in: number;
  tok_out: number;
}

export interface ClaudeCodeInfo {
  token: { saved: boolean; masked: string | null; saved_at: string | null };
  status: ClaudeCodeStatus | null;
  statusline: ClaudeCodeStatusline | null;
  token_buckets?: ClaudeCodeTokenBucket[];
  previous_week?: ClaudeCodePreviousWeek | null;
}

/** The last finished 7-day window: its final reading and the tokens recorded up to then. */
export interface ClaudeCodePreviousWeek {
  resets_at: string;
  utilization: number;
  tokens: number;
}

export interface RestCacheSetting {
  name: string;
  configured: boolean;
  base_url?: string;
  auth?: boolean;
  cache_ttl_s?: number;
  rps?: number;
  user_agent?: string | null;
  forwarded_headers?: string[];
  detail?: string;
}

/** Saved by the proxy at startup (settings key `proxy.cache_settings`). */
export interface CacheSettings {
  updated_at: string;
  llm: { applies_to: string; ttl_s: number | null; key: string; opt_out: string; rules: string[] };
  rest: RestCacheSetting[];
  // Absent in snapshots saved before they were added.
  rest_default_forwarded_headers?: string[];
  rest_unkeyed_headers?: string[];
  rest_rules: string[];
  brave: { cached: boolean; reason: string };
}

/** Traces in the last 1, 5, 15 and 60 minutes */
export interface RecentTracesResponse {
  m1: number;
  m5: number;
  m15: number;
  m60: number;
}

export interface CacheUsage {
  provider: string;
  calls: number;
  hits: number;
}

export interface CacheSettingsResponse {
  settings: CacheSettings | null;
  usage: CacheUsage[];
}

export interface Balance {
  currency: string;
  available: number;
  /** What `available` is made up of, by the provider's own terms. */
  breakdown: Record<string, number>;
}

/** What the proxy's /balances returns (llmproxy/balances.py) */
export interface BalancesResponse {
  checked_at: string;
  /** `balances` has one entry per currency, none when `error` is set. */
  providers: { provider: string; balances: Balance[]; error: string | null }[];
}
