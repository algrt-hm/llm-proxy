// Per-token prices from models.dev (USD per million tokens), for the dashboard's
// estimated cost. Server-side only: the stats API route prices its rows.

// type=all: every provider and model models.dev prices, not just the default listing.
const MODELS_DEV_URL = "https://models.dev/api.json?type=all";
const MAX_AGE_MS = 24 * 60 * 60 * 1000;
// The stats route waits on this fetch, and Node's fetch has no overall
// timeout (undici allows 300 s for headers), so a hanging models.dev would
// stall the dashboard. After a failure, wait before trying again rather than
// retrying on every stats request.
const FETCH_TIMEOUT_MS = 5_000;
const RETRY_MS = 5 * 60 * 1000;

// models.dev names providers by company: the proxy's gemini is its google,
// moonshot its moonshotai.
const MODELS_DEV_PROVIDER: Record<string, string> = { gemini: "google", moonshot: "moonshotai" };

export interface ModelCost {
  input: number;
  output: number;
  reasoning?: number;
  cache_read?: number;
  cache_write?: number;
}

// Prices models.dev doesn't carry, by proxy provider then model. Checked
// against the provider's own pricing page; drop an entry once models.dev has it.
const LOCAL_PRICES: Record<string, Record<string, ModelCost>> = {
  cerebras: {
    // cerebras.ai/pricing, 12 Dec 2026: limited preview through 13 Jan 2027,
    // so the rate may not hold after that.
    "inkling-2-small": { input: 0.19, output: 1.5 },
  },
  gemini: {
    // Gone from Google's pricing page (aistudio.google.com/docs/pricing, 12 Dec
    // 2026), which lists its successor gemini-3.1-pro-preview at these rates
    // for prompts up to 200k tokens, as models.dev's resellers list 3 Pro. The
    // $4 / $18 / $0.40 tier above 200k isn't applied (per-request sizes are
    // gone). Thinking tokens are billed as output (no reasoning rate).
    "gemini-3-pro-preview": { input: 2, output: 12, cache_read: 0.2 },
  },
};

type Catalog = Record<string, { models?: Record<string, { cost?: ModelCost }> }>;

let catalog: Catalog | null = null;
let fetchedAt = 0;
let nextAttempt = 0;
let inflight: Promise<Catalog | null> | null = null;

async function loadCatalog(): Promise<Catalog | null> {
  const now = Date.now();
  if (catalog && now - fetchedAt < MAX_AGE_MS) return catalog;
  // A recent failure: the stale copy (or none) until the retry time.
  if (now < nextAttempt) return catalog;
  inflight ??= fetch(MODELS_DEV_URL, { cache: "no-store", signal: AbortSignal.timeout(FETCH_TIMEOUT_MS) })
    .then((r) => (r.ok ? (r.json() as Promise<Catalog>) : Promise.reject(new Error(`HTTP ${r.status}`))))
    .then((data) => {
      catalog = data;
      fetchedAt = Date.now();
      return data;
    })
    .catch((error) => {
      // Keep a stale catalog rather than none; costs go blank without one.
      nextAttempt = Date.now() + RETRY_MS;
      console.warn(`models.dev pricing unavailable: ${error}`);
      return catalog;
    })
    .finally(() => {
      inflight = null;
    });
  return inflight;
}

/** A lookup of prices by provider and model, tried in the order given; null when no name is priced. */
export async function getPricer(): Promise<(provider: string, ...models: (string | null)[]) => ModelCost | null> {
  const data = await loadCatalog();
  return (provider, ...models) => {
    const listed = data?.[MODELS_DEV_PROVIDER[provider] ?? provider]?.models;
    for (const model of models) {
      const cost = model ? (listed?.[model]?.cost ?? LOCAL_PRICES[provider]?.[model]) : undefined;
      if (cost && typeof cost.input === "number" && typeof cost.output === "number") return cost;
    }
    return null;
  };
}

/**
 * Cost in USD at the model's base rates. Cache reads and writes are part of
 * the prompt tokens, so they are taken out of the input before being priced
 * at their own rates. Long-context tiers are not applied: the counts are
 * already summed, so per-request context sizes are gone.
 */
export function estimateCost(
  cost: ModelCost,
  t: { tok_in: number; tok_out: number; tok_think: number; tok_cached_in: number; tok_cached_out: number }
): number {
  const uncached = Math.max(0, t.tok_in - t.tok_cached_in - t.tok_cached_out);
  return (
    (uncached * cost.input +
      t.tok_cached_in * (cost.cache_read ?? cost.input) +
      t.tok_cached_out * (cost.cache_write ?? cost.input) +
      t.tok_out * cost.output +
      Math.max(0, t.tok_think) * (cost.reasoning ?? cost.output)) /
    1_000_000
  );
}

// Upstreams that charge nothing: the self-hosted LLM server, and these REST
// ones (any other REST upstream stays unpriced).
// The public Nominatim and OSRM demo servers are free under OSMF's usage policy.
export const FREE_UPSTREAMS = new Set(["local", "tfl", "bbc_weather", "bbc_locator", "nominatim", "osrm"]);

// Brave Search API, per its pricing page (api-dashboard.search.brave.com/documentation/pricing):
// prepaid per call, billed for successful calls. The $5 monthly credit is not
// deducted.
const BRAVE_SEARCH_PER_CALL = 0.005; // web, news, images, videos, llm/context
const BRAVE_LOOKUP_PER_CALL = 0.0005; // spellcheck, suggest
const BRAVE_ANSWERS_PER_CALL = 0.004; // chat/completions, plus tokens
const BRAVE_ANSWERS_PER_TOKEN = 5 / 1_000_000; // input and output alike

/** USD for a Brave endpoint (the trace's model is its path) over its successful calls. */
export function braveCost(t: { model: string | null; ok: number; tok_in: number; tok_out: number }): number {
  const endpoint = t.model ?? "";
  if (endpoint.startsWith("spellcheck") || endpoint.startsWith("suggest")) return t.ok * BRAVE_LOOKUP_PER_CALL;
  if (endpoint.startsWith("chat/")) {
    // tiktoken counts stand in for Brave's own token counts.
    return t.ok * BRAVE_ANSWERS_PER_CALL + (t.tok_in + t.tok_out) * BRAVE_ANSWERS_PER_TOKEN;
  }
  return t.ok * BRAVE_SEARCH_PER_CALL;
}
