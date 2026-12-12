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

export interface ProviderModels {
  providers: Record<string, string[]>;
}

export interface ProviderModelStat {
  provider: string;
  /** null for a REST upstream: its calls are one row, not one per path */
  model: string | null;
  /** Most frequent `model` reported in the response bodies for this model (in); null when none report one (errors, pass-throughs) */
  model_out: string | null;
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

export interface StatsResponse {
  by_provider_model: ProviderModelStat[];
  totals: StatsTotals;
}

// One request on the latency page: [trace id, epoch ms, latency ms, status code]
export type LatencyPoint = [number, number, number, number | null];

export interface LatencySeries {
  provider: string;
  model: string;
  n: number;
  // Latency in ms over every request in the window; stddev is the population one.
  mean: number;
  stddev: number;
  // Same order as LatencyResponse.percentiles
  percentiles: number[];
  points: LatencyPoint[];
}

export interface LatencyResponse {
  percentiles: number[];
  series: LatencySeries[];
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
  model: string;
  traces: number;
  cache_hits: number;
  hit_pct: number;
}

export interface CacheHitStatsResponse {
  items: CacheHitStat[];
}
