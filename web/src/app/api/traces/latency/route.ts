import { NextRequest, NextResponse } from "next/server";
import { PROVIDER_COLORS } from "@/lib/constants";
import pool from "@/lib/db";
import {
  EFFORT_LEVEL,
  parseJsonbLateral,
  REASONED,
  reportedReasoning,
  requestEffort,
} from "@/lib/sql";
import type { LatencyGroupBy } from "@/lib/types";

// Percentiles drawn on the latency page, in this order.
const PERCENTILES = [0.5, 0.75, 0.9, 0.95, 0.99];

const LLM_PROVIDERS = Object.keys(PROVIDER_COLORS);

export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const since = searchParams.get("since");
  const until = searchParams.get("until");
  const okOnly = searchParams.get("ok_only") === "1";
  const groupBy: LatencyGroupBy =
    searchParams.get("group_by") === "provider" ? "provider" : "model_out";
  const byEffort = searchParams.get("by_effort") === "1";
  const effort = searchParams.get("effort")?.trim().toLowerCase() || null;
  const byReasoning = searchParams.get("by_reasoning") === "1";
  const reasoning = searchParams.get("reasoning")?.trim().toLowerCase() || null;

  const conditions: string[] = ["latency_ms IS NOT NULL"];
  const params: (string | string[])[] = [LLM_PROVIDERS];
  let idx = 2;

  if (okOnly) {
    conditions.push("status_code >= 200", "status_code < 300");
  }
  if (since) {
    conditions.push(`created_at >= $${idx++}`);
    params.push(since);
  }
  if (until) {
    conditions.push(`created_at <= $${idx++}`);
    params.push(until);
  }

  // Requests are only parsed when splitting or filtering by effort or reasoning.
  const requested =
    effort || byEffort || reasoning || byReasoning ? requestEffort("$1") : null;

  // These filter the grouped rows, after in_to_out, so a failure's model
  // resolves the same with or without them.
  const filters: string[] = [];
  if (effort) {
    filters.push(`effort = $${idx++}`);
    params.push(effort);
  }
  if (reasoning) {
    filters.push(`reasoning = $${idx++}`);
    params.push(reasoning);
  }

  // LLM providers use the model the response reports (model out). When a
  // failed response reports none, resolve via the modal reported model for
  // (provider, model) in this window, falling back to the requested model so
  // errors stay in their model's panel and percentiles. Brave uses its
  // endpoint path; REST upstreams use the first path segment (Journey, StopPoint).
  const ctes = `
    WITH raw AS MATERIALIZED (
      SELECT
        id,
        created_at,
        provider,
        model,
        latency_ms,
        status_code,
        ${requested?.column ?? "NULL::text"} AS effort,
        ${reportedReasoning("$1")} AS reasoning,
        CASE WHEN provider = ANY($1) THEN r ->> 'model' END AS resp_model
      FROM traces,
      ${parseJsonbLateral("response_json")}${requested ? `,\n      ${requested.lateral}` : ""}
      WHERE ${conditions.join(" AND ")}
    ),
    in_to_out AS (
      SELECT provider, model, mode() WITHIN GROUP (ORDER BY resp_model) AS resolved_model
      FROM raw
      WHERE provider = ANY($1) AND resp_model IS NOT NULL
      GROUP BY provider, model
    ),
    t AS (
      SELECT
        raw.id,
        raw.created_at,
        raw.provider,
        raw.latency_ms,
        raw.status_code,
        ${EFFORT_LEVEL} AS effort,
        ${REASONED} AS reasoning,
        CASE
          WHEN raw.provider = ANY($1) THEN COALESCE(raw.resp_model, m.resolved_model, raw.model)
          WHEN raw.provider = 'brave' THEN raw.model
          ELSE split_part(raw.model, '/', 1)
        END AS model_out
      FROM raw
      LEFT JOIN in_to_out m ON m.provider = raw.provider AND m.model = raw.model
    )
  `;

  const metrics = `
    COUNT(*) AS n,
    AVG(latency_ms) AS mean, STDDEV_POP(latency_ms) AS stddev,
    percentile_cont(ARRAY[${PERCENTILES.join(", ")}]) WITHIN GROUP (ORDER BY latency_ms) AS percentiles,
    json_agg(json_build_array(
      id, (EXTRACT(EPOCH FROM created_at) * 1000)::bigint, latency_ms, status_code, model_out
    ) ORDER BY created_at) AS points
  `;

  // Columns that make a panel; the others come back null.
  const groupColumns = ["provider"];
  if (groupBy === "model_out") groupColumns.push("model_out");
  if (byEffort) groupColumns.push("effort");
  if (byReasoning) groupColumns.push("reasoning");
  const column = (name: string) => (groupColumns.includes(name) ? name : "NULL::text");

  const query = `
    ${ctes}
    SELECT provider, ${column("model_out")} AS model, ${column("effort")} AS effort,
      ${column("reasoning")} AS reasoning, ${metrics}
    FROM t
    ${filters.length > 0 ? `WHERE ${filters.join(" AND ")}` : ""}
    GROUP BY ${groupColumns.join(", ")}
    ORDER BY n DESC, ${groupColumns.map((name) => `t.${name} NULLS LAST`).join(", ")}
  `;

  const { rows } = await pool.query(query, params);

  const series = rows.map((r) => ({
    provider: r.provider,
    model: r.model ?? null,
    effort: r.effort ?? null,
    reasoning: r.reasoning ?? null,
    n: Number(r.n),
    mean: Number(r.mean),
    stddev: Number(r.stddev),
    percentiles: (r.percentiles as number[]).map(Number),
    points: r.points,
  }));

  return NextResponse.json({
    group_by: groupBy,
    by_effort: byEffort,
    effort,
    by_reasoning: byReasoning,
    reasoning,
    percentiles: PERCENTILES,
    series,
  });
}
