import { NextRequest, NextResponse } from "next/server";
import pool from "@/lib/db";
import { PROVIDER_COLORS } from "@/lib/constants";
import { parseJsonbLateral } from "@/lib/sql";

// Rows use the same model as the dashboard's default grouping (Model (out)):
// for an LLM provider the model the failed response reports, else the model
// its requested model's successful responses most often report in this
// window, else the requested model. Brave keeps its endpoint; a REST
// upstream's paths carry their arguments, so they are grouped by first segment.
const LLM_PROVIDERS = Object.keys(PROVIDER_COLORS);

export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const since = searchParams.get("since");
  const until = searchParams.get("until");

  const conditions: string[] = [];
  const params: (string | string[])[] = [LLM_PROVIDERS];
  let idx = 2;

  if (since) {
    conditions.push(`created_at >= $${idx++}`);
    params.push(since);
  }
  if (until) {
    conditions.push(`created_at <= $${idx++}`);
    params.push(until);
  }

  const inWindow = conditions.map((c) => ` AND ${c}`).join("");

  const query = `
    WITH failed AS (
      SELECT
        id,
        created_at,
        provider,
        model,
        status_code,
        CASE WHEN provider = ANY($1) THEN r ->> 'model' END AS resp_model,
        COALESCE(
          NULLIF(TRIM(error), ''),
          NULLIF(TRIM(r #>> '{error,message}'), ''),
          NULLIF(TRIM(r ->> 'message'), ''),
          NULLIF(TRIM(r ->> 'detail'), ''),
          NULLIF(TRIM(r #>> '{error,code}'), '')
        ) AS err_msg
      FROM traces,
      ${parseJsonbLateral("response_json")}
      WHERE (status_code IS NULL OR status_code >= 400)${inWindow}
    ),
    -- Only the requested models that failed need resolving, so only their
    -- successful responses are parsed.
    in_to_out AS (
      SELECT provider, model, mode() WITHIN GROUP (ORDER BY r ->> 'model') AS resolved_model
      FROM traces,
      ${parseJsonbLateral("response_json")}
      WHERE provider = ANY($1)
        AND status_code >= 200 AND status_code < 300${inWindow}
        AND (provider, model) IN (SELECT provider, model FROM failed)
      GROUP BY provider, model
    ),
    resolved AS (
      SELECT
        f.id,
        f.created_at,
        f.provider,
        CASE
          WHEN f.provider = ANY($1) THEN COALESCE(f.resp_model, m.resolved_model, f.model)
          WHEN f.provider = 'brave' THEN f.model
          ELSE split_part(f.model, '/', 1)
        END AS model,
        f.status_code,
        f.err_msg
      FROM failed f
      LEFT JOIN in_to_out m ON m.provider = f.provider AND m.model = f.model
    )
    SELECT
      provider,
      model,
      status_code,
      COUNT(*) AS count,
      MAX(created_at) AS last_seen,
      (ARRAY_AGG(id ORDER BY created_at DESC, id DESC))[1] AS latest_trace_id,
      (ARRAY_AGG(err_msg ORDER BY created_at DESC, id DESC) FILTER (WHERE err_msg IS NOT NULL))[1] AS error
    FROM resolved
    GROUP BY provider, model, status_code
    ORDER BY count DESC, last_seen DESC, provider, model
  `;

  const { rows } = await pool.query(query, params);

  return NextResponse.json({
    items: rows.map((r) => ({
      provider: r.provider,
      model: r.model,
      status_code: r.status_code !== null ? Number(r.status_code) : null,
      count: Number(r.count),
      last_seen: r.last_seen ? r.last_seen.toISOString() : null,
      latest_trace_id: Number(r.latest_trace_id),
      error: r.error ?? null,
    })),
  });
}
