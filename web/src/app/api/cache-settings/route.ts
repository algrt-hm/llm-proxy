import { NextRequest, NextResponse } from "next/server";
import pool from "@/lib/db";

// Written by the proxy at every startup (llmproxy/cache_settings.py).
const SETTINGS_KEY = "proxy.cache_settings";

export const dynamic = "force-dynamic";

/** The proxy's last saved cache settings, or null before it has saved any. */
async function savedSettings(): Promise<unknown> {
  try {
    const { rows } = await pool.query("SELECT value FROM settings WHERE key = $1", [SETTINGS_KEY]);
    return rows.length ? JSON.parse(rows[0].value) : null;
  } catch (err) {
    // No settings table yet: the proxy creates it when it starts.
    if ((err as { code?: string } | null)?.code === "42P01") return null;
    if (err instanceof SyntaxError) return null;
    throw err;
  }
}

export async function GET(request: NextRequest) {
  const since = request.nextUrl.searchParams.get("since");
  const where = since ? "WHERE created_at >= $1" : "";
  const params = since ? [since] : [];

  // Cache hits are not traces, so the two counts don't overlap: every trace is
  // a request that went upstream, every cache_hits row one that didn't.
  const usage = pool.query(
    `SELECT provider, COALESCE(t.calls, 0) AS calls, COALESCE(h.hits, 0) AS hits
     FROM (SELECT provider, COUNT(*) AS calls FROM traces ${where} GROUP BY provider) t
     FULL OUTER JOIN (SELECT provider, COUNT(*) AS hits FROM cache_hits ${where} GROUP BY provider) h USING (provider)
     ORDER BY provider`,
    params
  );
  const [settings, { rows }] = await Promise.all([savedSettings(), usage]);

  return NextResponse.json({
    settings,
    usage: rows.map((r) => ({ provider: r.provider, calls: Number(r.calls), hits: Number(r.hits) })),
  });
}
