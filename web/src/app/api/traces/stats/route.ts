import { NextRequest, NextResponse } from "next/server";
import pool from "@/lib/db";
import { PROVIDER_COLORS } from "@/lib/constants";
import { FREE_REST_UPSTREAMS, braveCost, estimateCost, getPricer } from "@/lib/pricing";

export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const since = searchParams.get("since");
  const until = searchParams.get("until");

  const conditions: string[] = [];
  const params: (string | string[])[] = [];
  let idx = 1;

  if (since) {
    conditions.push(`created_at >= $${idx++}`);
    params.push(since);
  }
  if (until) {
    conditions.push(`created_at <= $${idx++}`);
    params.push(until);
  }

  const where = conditions.length > 0 ? `WHERE ${conditions.join(" AND ")}` : "";

  // Providers whose rows are per model (or, for Brave, per endpoint, which
  // sets its price). A REST upstream's paths carry their arguments, so its
  // calls make one row with no model.
  const perModel = `$${idx++}`;
  params.push([...Object.keys(PROVIDER_COLORS), "brave"]);

  // Each response is parsed once (the lateral subquery; OFFSET 0 keeps the
  // planner from inlining it into every expression that reads r), and only
  // the fields the stats need leave t. The proxy stores json.dumps output, so
  // text without "\u0000" casts as is. jsonb rejects a \u0000 escape, so text
  // with one is checked: used as is when the match was a literal "\\u0000"
  // (still valid), else with the escapes stripped, else null rather than
  // failing the whole query.
  const stripped = `replace(response_json, '\\u0000', '')`;
  // A number at that path in the response, else null: providers disagree on
  // shapes (Perplexity's usage.cost is an object), and a bad cast would fail
  // the whole query.
  const num = (path: string) =>
    `CASE WHEN jsonb_typeof(r #> '${path}') = 'number' THEN (r #>> '${path}')::numeric END`;
  const traces = `WITH t AS (
    SELECT provider,
    CASE WHEN provider = ANY(${perModel}) THEN model END AS model,
    latency_ms, status_code,
    r ->> 'model' AS model_out,
    -- LLM traces report usage in the response; the pass-throughs (Brave, REST
    -- upstreams) have tiktoken counts in tok_in / tok_out instead.
    COALESCE(${num("{usage,prompt_tokens}")}, tok_in) AS u_in,
    COALESCE(${num("{usage,completion_tokens}")}, tok_out) AS u_out,
    COALESCE(${num("{usage,total_tokens}")}, COALESCE(tok_in, 0) + COALESCE(tok_out, 0)) AS u_total,
    -- Prompt-cache reads and writes, as the providers report them (OpenAI,
    -- OpenRouter, DeepSeek, Cerebras); a subset of u_in, not added to it.
    ${num("{usage,prompt_tokens_details,cached_tokens}")} AS u_cached_in,
    ${num("{usage,prompt_tokens_details,cache_write_tokens}")} AS u_cached_out,
    -- What the provider says it charged: OpenRouter's usage.cost, Perplexity's
    -- usage.cost.total_cost (request fee included).
    COALESCE(${num("{usage,cost}")}, ${num("{usage,cost,total_cost}")}) AS cost_reported
    FROM traces,
    LATERAL (SELECT CASE
      WHEN strpos(response_json, '\\u0000') = 0 THEN response_json::jsonb
      WHEN pg_input_is_valid(response_json, 'jsonb') THEN response_json::jsonb
      WHEN pg_input_is_valid(${stripped}, 'jsonb') THEN ${stripped}::jsonb
    END AS r OFFSET 0) parsed
    ${where}
  )`;

  // One pass over t for both the per-model rows and the overall totals (the
  // empty grouping set): parsing every response is most of the query's time.
  const query = `
    ${traces}
    SELECT GROUPING(provider, model) = 3 AS is_total, provider,
    -- The model the responses most often report; failures report none and
    -- are ignored here, but still count in the row's traces and success rate.
    mode() WITHIN GROUP (ORDER BY model_out) AS model_out,
    model, COUNT(*) AS traces,
    ROUND(AVG(latency_ms)::numeric, 0) AS avg_ms,
    SUM(CASE WHEN status_code >= 200 AND status_code < 300 THEN 1 ELSE 0 END) AS ok,
    SUM(CASE WHEN status_code IS NULL OR status_code >= 400 THEN 1 ELSE 0 END) AS errors,
    COALESCE(SUM(u_in), 0) AS tok_in,
    COALESCE(SUM(u_out), 0) AS tok_out,
    COALESCE(SUM(u_total), 0) AS tok_total,
    COALESCE(SUM(u_total), 0) - COALESCE(SUM(u_in), 0) - COALESCE(SUM(u_out), 0) AS tok_think,
    COALESCE(SUM(u_cached_in), 0) AS tok_cached_in,
    COALESCE(SUM(u_cached_out), 0) AS tok_cached_out,
    SUM(cost_reported) AS cost_reported,
    COUNT(cost_reported) AS cost_reported_n
    FROM t
    GROUP BY GROUPING SETS ((provider, model), ())
    ORDER BY is_total, traces DESC, model_out NULLS LAST, model NULLS LAST, provider
  `;

  const [result, price] = await Promise.all([pool.query(query, params), getPricer()]);
  const rows = result.rows.filter((r) => !r.is_total);

  const by_provider_model = rows.map((r) => {
    const row = {
    provider: r.provider,
    model: r.model,
    model_out: r.model_out ?? null,
    traces: Number(r.traces),
    avg_ms: r.avg_ms ? Number(r.avg_ms) : 0,
    ok: Number(r.ok),
    errors: Number(r.errors),
    tok_in: Number(r.tok_in),
    tok_out: Number(r.tok_out),
    tok_total: Number(r.tok_total),
    tok_think: Number(r.tok_think),
    tok_cached_in: Number(r.tok_cached_in),
    tok_cached_out: Number(r.tok_cached_out),
    };
    if (row.provider === "brave")
      return { ...row, cost: braveCost(row), cost_source: "per_call" as const };
    if (FREE_REST_UPSTREAMS.has(row.provider)) return { ...row, cost: 0, cost_source: "free" as const };
    // Any other REST upstream: no price known.
    if (!(row.provider in PROVIDER_COLORS)) return { ...row, cost: null, cost_source: null };
    if (r.cost_reported !== null) {
      // Only the traces that reported a cost are in the sum: fewer than the
      // successes means some were left out, so say so.
      const partial = Number(r.cost_reported_n) < row.ok;
      return {
        ...row,
        cost: Number(r.cost_reported),
        cost_source: partial ? ("partial" as const) : ("reported" as const),
      };
    }
    // The model the responses name first (a dated snapshot), then the one asked for.
    const rates = price(row.provider, row.model_out, row.model);
    return rates
      ? { ...row, cost: estimateCost(rates, row), cost_source: "estimated" as const }
      : { ...row, cost: null, cost_source: null };
  });

  const t = result.rows.find((r) => r.is_total);
  const totals = t
    ? {
        traces: Number(t.traces),
        avg_ms: t.avg_ms ? Number(t.avg_ms) : 0,
        ok: Number(t.ok),
        errors: Number(t.errors),
        tok_in: Number(t.tok_in),
        tok_out: Number(t.tok_out),
        tok_total: Number(t.tok_total),
        tok_think: Number(t.tok_think),
        tok_cached_in: Number(t.tok_cached_in),
        tok_cached_out: Number(t.tok_cached_out),
      }
    : {};

  return NextResponse.json({ by_provider_model, totals });
}
