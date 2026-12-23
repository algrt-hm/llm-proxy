import { NextRequest, NextResponse } from "next/server";
import { PROVIDER_COLORS } from "@/lib/constants";
import pool from "@/lib/db";
import { parseJsonbLateral } from "@/lib/sql";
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
        CASE WHEN provider = ANY($1) THEN r ->> 'model' END AS resp_model
      FROM traces,
      ${parseJsonbLateral("response_json")}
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

  const query =
    groupBy === "provider"
      ? `
        ${ctes}
        SELECT provider, NULL::text AS model, ${metrics}
        FROM t
        GROUP BY provider
        ORDER BY n DESC, provider
      `
      : `
        ${ctes}
        SELECT provider, model_out AS model, ${metrics}
        FROM t
        GROUP BY provider, model_out
        ORDER BY n DESC, provider, model_out NULLS LAST
      `;

  const { rows } = await pool.query(query, params);

  const series = rows.map((r) => ({
    provider: r.provider,
    model: r.model ?? null,
    n: Number(r.n),
    mean: Number(r.mean),
    stddev: Number(r.stddev),
    percentiles: (r.percentiles as number[]).map(Number),
    points: r.points,
  }));

  return NextResponse.json({ group_by: groupBy, percentiles: PERCENTILES, series });
}
