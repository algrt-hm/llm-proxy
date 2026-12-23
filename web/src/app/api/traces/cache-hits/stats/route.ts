import { NextRequest, NextResponse } from "next/server";
import pool from "@/lib/db";
import { PROVIDER_COLORS } from "@/lib/constants";
import { parseJsonbLateral } from "@/lib/sql";
import type { ModelGroupBy } from "@/lib/types";

export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const since = searchParams.get("since");
  const until = searchParams.get("until");
  const groupBy: ModelGroupBy =
    searchParams.get("group_by") === "model_in" ? "model_in" : "model_out";

  const traceConditions: string[] = [
    "t.status_code >= 200",
    "t.status_code < 300",
  ];
  const cacheConditions: string[] = [];
  const params: (string | string[])[] = [];
  let idx = 1;

  if (since) {
    traceConditions.push(`t.created_at >= $${idx}`);
    cacheConditions.push(`ch.created_at >= $${idx}`);
    params.push(since);
    idx++;
  }
  if (until) {
    traceConditions.push(`t.created_at <= $${idx}`);
    cacheConditions.push(`ch.created_at <= $${idx}`);
    params.push(until);
    idx++;
  }

  const llmProviders = Object.keys(PROVIDER_COLORS);
  const llmParam = `$${idx++}`;
  params.push(llmProviders);

  const perModelParam = groupBy === "model_in" ? `$${idx++}` : "";
  if (groupBy === "model_in") {
    params.push([...llmProviders, "brave"]);
  }

  const traceWhere = traceConditions.join(" AND ");
  const cacheWhere =
    cacheConditions.length > 0
      ? `WHERE ${cacheConditions.join(" AND ")}`
      : "";

  const query =
    groupBy === "model_out"
      ? `
        WITH t AS (
          SELECT t.provider,
            CASE
              WHEN t.provider = ANY(${llmParam}) THEN COALESCE(r ->> 'model', t.model)
              WHEN t.provider = 'brave' THEN t.model
            END AS model_out,
            COUNT(*) AS traces
          FROM traces t,
          ${parseJsonbLateral("t.response_json", "r")}
          WHERE ${traceWhere}
          GROUP BY 1, 2
        ),
        c AS (
          SELECT ch.provider,
            CASE
              WHEN ch.provider = ANY(${llmParam}) THEN COALESCE(cr ->> 'model', ch.model)
              WHEN ch.provider = 'brave' THEN ch.model
            END AS model_out,
            COUNT(*) AS cache_hits
          FROM cache_hits ch
          LEFT JOIN traces ct ON ct.id = ch.cached_trace_id,
          ${parseJsonbLateral("ct.response_json", "cr")}
          ${cacheWhere}
          GROUP BY 1, 2
        )
        SELECT
          COALESCE(t.provider, c.provider) AS provider,
          NULL::text AS model,
          COALESCE(t.model_out, c.model_out) AS model_out,
          COALESCE(t.traces, 0) AS traces,
          COALESCE(c.cache_hits, 0) AS cache_hits,
          ROUND(
            COALESCE(c.cache_hits, 0) * 100.0
            / NULLIF(COALESCE(t.traces, 0) + COALESCE(c.cache_hits, 0), 0),
            1
          ) AS hit_pct
        FROM t
        FULL OUTER JOIN c
          ON t.provider = c.provider
          AND t.model_out IS NOT DISTINCT FROM c.model_out
        ORDER BY traces DESC, cache_hits DESC, provider, model_out NULLS LAST
      `
      : `
        WITH t AS (
          SELECT t.provider,
            CASE WHEN t.provider = ANY(${perModelParam}) THEN t.model END AS model,
            mode() WITHIN GROUP (
              ORDER BY CASE WHEN t.provider = ANY(${llmParam}) THEN r ->> 'model' END
            ) AS model_out,
            COUNT(*) AS traces
          FROM traces t,
          ${parseJsonbLateral("t.response_json", "r")}
          WHERE ${traceWhere}
          GROUP BY 1, 2
        ),
        c AS (
          SELECT ch.provider,
            CASE WHEN ch.provider = ANY(${perModelParam}) THEN ch.model END AS model,
            mode() WITHIN GROUP (
              ORDER BY CASE WHEN ch.provider = ANY(${llmParam}) THEN cr ->> 'model' END
            ) AS model_out,
            COUNT(*) AS cache_hits
          FROM cache_hits ch
          LEFT JOIN traces ct ON ct.id = ch.cached_trace_id,
          ${parseJsonbLateral("ct.response_json", "cr")}
          ${cacheWhere}
          GROUP BY 1, 2
        )
        SELECT
          COALESCE(t.provider, c.provider) AS provider,
          COALESCE(t.model, c.model) AS model,
          COALESCE(t.model_out, c.model_out) AS model_out,
          COALESCE(t.traces, 0) AS traces,
          COALESCE(c.cache_hits, 0) AS cache_hits,
          ROUND(
            COALESCE(c.cache_hits, 0) * 100.0
            / NULLIF(COALESCE(t.traces, 0) + COALESCE(c.cache_hits, 0), 0),
            1
          ) AS hit_pct
        FROM t
        FULL OUTER JOIN c
          ON t.provider = c.provider
          AND t.model IS NOT DISTINCT FROM c.model
        ORDER BY traces DESC, cache_hits DESC, provider, model_out NULLS LAST, model NULLS LAST
      `;

  const { rows } = await pool.query(query, params);

  return NextResponse.json({
    group_by: groupBy,
    items: rows.map((r) => ({
      provider: r.provider,
      model: r.model ?? null,
      model_out: r.model_out ?? null,
      traces: Number(r.traces),
      cache_hits: Number(r.cache_hits),
      hit_pct: r.hit_pct ? Number(r.hit_pct) : 0,
    })),
  });
}
