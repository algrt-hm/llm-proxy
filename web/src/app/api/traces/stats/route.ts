import { NextRequest, NextResponse } from "next/server";
import pool from "@/lib/db";
import { PROVIDER_COLORS } from "@/lib/constants";
import { FREE_REST_UPSTREAMS, braveCost, estimateCost, getPricer } from "@/lib/pricing";
import { parseJsonbLateral } from "@/lib/sql";
import type { ModelGroupBy } from "@/lib/types";

export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const since = searchParams.get("since");
  const until = searchParams.get("until");
  const groupBy: ModelGroupBy =
    searchParams.get("group_by") === "model_in" ? "model_in" : "model_out";
  const okOnly = searchParams.get("ok_only") === "1";
  const byEffort = searchParams.get("by_effort") === "1";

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

  const llmProviders = Object.keys(PROVIDER_COLORS);
  const llmParam = `$${idx++}`;
  params.push(llmProviders);

  // Providers whose rows are per model (or, for Brave, per endpoint, which
  // sets its price). A REST upstream's paths carry their arguments, so its
  // calls make one row with no model.
  const perModelParam = `$${idx++}`;
  params.push([...llmProviders, "brave"]);

  // A number at that path in the response, else null: providers disagree on
  // shapes (Perplexity's usage.cost is an object), and a bad cast would fail
  // the whole query.
  const num = (path: string) =>
    `CASE WHEN jsonb_typeof(r #> '${path}') = 'number' THEN (r #>> '${path}')::numeric END`;

  // Effort as requested: responses don't report one. Requests are large, so only
  // those with one of these keys are parsed (inside message text the quotes are
  // escaped, so it rarely matches), and none unless rows are split by effort.
  // Embeddings have no effort.
  const requestLateral = byEffort
    ? `,
    ${parseJsonbLateral(
      "request_json",
      "q",
      `provider = ANY(${llmParam}) AND (
        strpos(request_json, '"reasoning_effort"') > 0
        OR strpos(request_json, '"reasoning"') > 0
        OR strpos(request_json, '"thinking"') > 0)`
    )}`
    : "";
  const effort = byEffort
    ? `CASE WHEN provider = ANY(${llmParam}) AND model NOT ILIKE '%embed%' THEN COALESCE(
        NULLIF(lower(trim(q ->> 'reasoning_effort')), ''),
        NULLIF(lower(trim(q #>> '{reasoning,effort}')), ''),
        CASE WHEN q #>> '{reasoning,enabled}' = 'false' OR q #>> '{thinking,type}' = 'disabled' THEN 'off' END,
        'default') END`
    : "NULL::text";

  const traces = `WITH raw AS MATERIALIZED (
    SELECT provider,
    CASE WHEN provider = ANY(${perModelParam}) THEN model END AS model,
    latency_ms, status_code,
    CASE WHEN provider = ANY(${llmParam}) THEN r ->> 'model' END AS resp_model,
    ${effort} AS effort,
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
    ${parseJsonbLateral("response_json")}${requestLateral}
    ${where}
  ),
  -- Map each requested LLM model to its most frequent reported model in this
  -- window, so failed requests (which report no response model) merge into
  -- their alias/snapshot's model_out row instead of splitting or turning null.
  in_to_out AS (
    SELECT provider, model, mode() WITHIN GROUP (ORDER BY resp_model) AS resolved_model
    FROM raw
    WHERE provider = ANY(${llmParam}) AND resp_model IS NOT NULL
    GROUP BY provider, model
  ),
  t AS (
    SELECT
      raw.provider,
      raw.model,
      raw.effort,
      raw.latency_ms,
      raw.status_code,
      ${
        groupBy === "model_out"
          ? `CASE
              WHEN raw.provider = ANY(${llmParam}) THEN COALESCE(raw.resp_model, m.resolved_model, raw.model)
              WHEN raw.provider = 'brave' THEN raw.model
            END`
          : `raw.resp_model`
      } AS model_out,
      raw.u_in, raw.u_out, raw.u_total,
      raw.u_cached_in, raw.u_cached_out,
      raw.cost_reported
    FROM raw
    LEFT JOIN in_to_out m ON m.provider = raw.provider AND m.model = raw.model
  )`;

  const aggMetrics = `
    COUNT(*) AS traces,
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
  `;

  const rowWhere = okOnly ? "WHERE status_code >= 200 AND status_code < 300" : "";

  const rowSelect =
    groupBy === "model_out"
      ? `SELECT 'row'::text AS kind, provider,
           model_out,
           NULL::text AS model,
           -- Most common requested model, used only as a fallback when models.dev
           -- prices an alias rather than the dated snapshot name.
           mode() WITHIN GROUP (ORDER BY model) AS model_in_fallback,
           effort,
           ${aggMetrics}
         FROM t
         ${rowWhere}
         GROUP BY provider, model_out, effort`
      : `SELECT 'row'::text AS kind, provider,
           -- The model the responses most often report; failures report none and
           -- are ignored here, but still count in the row's traces and success rate.
           mode() WITHIN GROUP (ORDER BY model_out) AS model_out,
           model,
           model AS model_in_fallback,
           effort,
           ${aggMetrics}
         FROM t
         ${rowWhere}
         GROUP BY provider, model, effort`;

  // One parse over traces (raw is materialized) feeds three summaries:
  // - 'row': By Provider / Model table (honors group_by, ok_only and by_effort)
  // - 'provider': provider-level charts (always all traces in range)
  // - 'total': overall dashboard summary cards (always all traces in range)
  const query = `
    ${traces}
    SELECT * FROM (
      ${rowSelect}
      UNION ALL
      SELECT 'provider'::text AS kind, provider,
        NULL::text AS model_out,
        NULL::text AS model,
        NULL::text AS model_in_fallback,
        NULL::text AS effort,
        ${aggMetrics}
      FROM t
      GROUP BY provider
      UNION ALL
      SELECT 'total'::text AS kind, NULL::text AS provider,
        NULL::text AS model_out,
        NULL::text AS model,
        NULL::text AS model_in_fallback,
        NULL::text AS effort,
        ${aggMetrics}
      FROM t
    ) combined
    ORDER BY
      CASE kind WHEN 'row' THEN 0 WHEN 'provider' THEN 1 ELSE 2 END,
      traces DESC,
      model_out NULLS LAST,
      model NULLS LAST,
      provider NULLS LAST,
      effort NULLS LAST
  `;

  const [result, price] = await Promise.all([pool.query(query, params), getPricer()]);
  const rows = result.rows.filter((r) => r.kind === "row");

  const by_provider_model = rows.map((r) => {
    const row = {
      provider: r.provider,
      model: r.model ?? null,
      model_out: r.model_out ?? null,
      effort: r.effort ?? null,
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
    if (row.provider === "brave") {
      const endpoint = groupBy === "model_out" ? row.model_out : row.model;
      return {
        ...row,
        cost: braveCost({ ...row, model: endpoint }),
        cost_source: "per_call" as const,
      };
    }
    if (FREE_REST_UPSTREAMS.has(row.provider)) {
      return { ...row, cost: 0, cost_source: "free" as const };
    }
    // Any other REST upstream: no price known.
    if (!(row.provider in PROVIDER_COLORS)) {
      return { ...row, cost: null, cost_source: null };
    }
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
    const rates = price(row.provider, row.model_out, r.model_in_fallback ?? null);
    return rates
      ? { ...row, cost: estimateCost(rates, row), cost_source: "estimated" as const }
      : { ...row, cost: null, cost_source: null };
  });

  const by_provider = result.rows
    .filter((r) => r.kind === "provider")
    .map((r) => ({
      provider: r.provider as string,
      traces: Number(r.traces),
      avg_ms: r.avg_ms ? Number(r.avg_ms) : 0,
      tok_in: Number(r.tok_in),
      tok_out: Number(r.tok_out),
      tok_total: Number(r.tok_total),
    }));

  const t = result.rows.find((r) => r.kind === "total");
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

  return NextResponse.json({
    group_by: groupBy,
    ok_only: okOnly,
    by_effort: byEffort,
    by_provider_model,
    by_provider,
    totals,
  });
}
