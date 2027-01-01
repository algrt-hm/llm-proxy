import { NextRequest, NextResponse } from "next/server";
import pool from "@/lib/db";
import { toFtsQuery } from "@/lib/search-index";
import { syncedIndex } from "@/lib/trace-search";
import type { TraceSearchResponse } from "@/lib/types";

export const dynamic = "force-dynamic";

const MAX_LIMIT = 200;

function badRequest(error: string): NextResponse {
  return NextResponse.json({ error }, { status: 400 });
}

/** A date parameter: null when absent, undefined when invalid. */
function dateParam(value: string | null): Date | null | undefined {
  if (!value) return null;
  const date = new Date(value);
  return Number.isNaN(date.getTime()) ? undefined : date;
}

/** Traces matching `q`, best first (BM25); takes the filters of GET /api/traces. */
export async function GET(request: NextRequest) {
  const { searchParams } = request.nextUrl;
  const query = toFtsQuery(searchParams.get("q") ?? "");
  if (!query) return badRequest("Enter at least one word to search for.");

  const limit = Number(searchParams.get("limit") ?? 50);
  const offset = Number(searchParams.get("offset") ?? 0);
  if (!Number.isInteger(limit) || limit < 1 || limit > MAX_LIMIT || !Number.isInteger(offset) || offset < 0) {
    return badRequest("Invalid limit or offset.");
  }
  const since = dateParam(searchParams.get("since"));
  const until = dateParam(searchParams.get("until"));
  if (since === undefined || until === undefined) return badRequest("Invalid since or until.");

  try {
    const { index, indexed, total: traceCount, syncing } = await syncedIndex();
    const { total, hits } = index.search(
      query,
      {
        provider: searchParams.get("provider"),
        model: searchParams.get("model"),
        status: searchParams.get("status_filter"),
        excludeEmbeddings: searchParams.get("exclude_embeddings") === "1",
        since,
        until,
      },
      limit,
      offset
    );

    const { rows } = await pool.query(
      `SELECT id, request_id, created_at, provider, model, status_code, latency_ms, error,
              request_json IS NOT NULL AS has_request,
              response_json IS NOT NULL AS has_response
       FROM traces WHERE id = ANY($1)`,
      [hits.map((h) => h.id)]
    );
    const byId = new Map(rows.map((r) => [r.id, r]));
    const body: TraceSearchResponse = {
      items: hits.flatMap((h) => {
        const row = byId.get(h.id);
        return row ? [{ ...row, created_at: row.created_at.toISOString(), snippet: h.snippet }] : [];
      }),
      total,
      limit,
      offset,
      indexing: syncing ? { indexed, total: traceCount } : null,
    };
    return NextResponse.json(body);
  } catch (err) {
    console.error("Trace search failed:", err);
    return NextResponse.json({ error: "Search failed: see the viewer's log." }, { status: 500 });
  }
}
