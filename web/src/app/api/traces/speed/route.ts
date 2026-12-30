import { NextRequest, NextResponse } from "next/server";
import { PROVIDER_COLORS } from "@/lib/constants";
import pool from "@/lib/db";
import {
  EFFORT_LEVEL,
  parseJsonbLateral,
  REASONED,
  reportedReasoning,
  requestEffort,
  TOKENS_IN,
  TOKENS_OUT,
} from "@/lib/sql";
import type { SpeedFits, SpeedPoint, SpeedSeries } from "@/lib/types";

const FIT_URL = new URL("/stats/speed", process.env.LLM_PROXY_URL || "http://localhost:6969");
const FIT_TIMEOUT_MS = 30_000;

/** The proxy does the statistics, with scipy. Without it the page still shows the requests, so null rather than an error. */
async function fitLines(groups: SpeedPoint[][]): Promise<SpeedFits | null> {
  try {
    const res = await fetch(FIT_URL, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({
        groups: groups.map((points) => ({ tokens: points.map((p) => p[3]), latency_ms: points.map((p) => p[4]) })),
      }),
      cache: "no-store",
      signal: AbortSignal.timeout(FIT_TIMEOUT_MS),
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return await res.json();
  } catch (err) {
    console.error("Could not get regressions from the proxy:", err);
    return null;
  }
}

/** Latency against output tokens for successful LLM requests, with a line fitted over them all and one per model (and effort). */
export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const byEffort = searchParams.get("by_effort") === "1";

  const conditions = [
    "provider = ANY($1)",
    "model NOT ILIKE '%embed%'",
    "status_code >= 200",
    "status_code < 300",
    "latency_ms IS NOT NULL",
  ];
  const filters = ["tokens_out > 0"];
  const params: (string | string[])[] = [Object.keys(PROVIDER_COLORS)];
  const add = (list: string[], name: string, sql: string) => {
    const value = searchParams.get(name)?.trim();
    if (!value) return;
    params.push(value);
    list.push(`${sql} $${params.length}`);
  };
  add(conditions, "since", "created_at >=");
  add(conditions, "until", "created_at <=");
  add(filters, "effort", "effort =");
  add(filters, "reasoning", "reasoning =");

  const requested = requestEffort("$1");
  const { rows } = await pool.query(
    `
    WITH raw AS MATERIALIZED (
      SELECT id, created_at, provider, latency_ms,
        COALESCE(r ->> 'model', model) AS model_out,
        ${TOKENS_IN} AS tokens_in,
        ${TOKENS_OUT} AS tokens_out,
        ${requested.column} AS effort,
        ${reportedReasoning("$1")} AS reasoning
      FROM traces,
      ${parseJsonbLateral("response_json")},
      ${requested.lateral}
      WHERE ${conditions.join(" AND ")}
    ),
    t AS (
      SELECT id, created_at, provider, latency_ms, model_out, tokens_in, tokens_out,
        ${EFFORT_LEVEL} AS effort,
        ${REASONED} AS reasoning
      FROM raw
    )
    SELECT provider, model_out AS model, ${byEffort ? "effort" : "NULL::text"} AS effort, json_agg(json_build_array(
      id, (EXTRACT(EPOCH FROM created_at) * 1000)::bigint, tokens_in, tokens_out,
      latency_ms, reasoning, effort, model_out
    ) ORDER BY created_at) AS points
    FROM t
    WHERE ${filters.join(" AND ")}
    GROUP BY provider, model_out${byEffort ? ", effort" : ""}
    ORDER BY COUNT(*) DESC, provider, model_out
    `,
    params
  );

  const groups = rows as Pick<SpeedSeries, "provider" | "model" | "effort" | "points">[];
  const fits = await fitLines(groups.map((g) => g.points));
  const series: SpeedSeries[] = groups.map((g, i) => ({
    ...g,
    n: g.points.length,
    fit: fits?.groups[i] ?? null,
  }));

  return NextResponse.json({ all_fit: fits?.all ?? null, min_requests: fits?.min_requests ?? null, series });
}
