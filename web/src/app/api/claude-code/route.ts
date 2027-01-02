import { NextResponse } from "next/server";
import pool from "@/lib/db";
import type { ClaudeCodePreviousWeek } from "@/lib/types";

// Settings shared with the proxy (llmproxy/claude_code.py): the dashboard
// writes the token, the proxy writes its status after every Claude Code run,
// and Claude Code's statusLine hook pushes live subscription usage.
const TOKEN_KEY = "claude_code.oauth_token";
const STATUS_KEY = "claude_code.status";
const STATUSLINE_KEY = "claude_code.statusline";
const PREVIOUS_WEEK_KEY = "claude_code.previous_week";
const MAX_TOKEN_LENGTH = 1000;

export const dynamic = "force-dynamic";

/** Enough of a token to recognise it: `sk-ant-oat01-…abcd` (same as the proxy). */
function mask(token: string): string {
  if (token.length <= 24) return `…${token.slice(-4)}`;
  return `${token.slice(0, 13)}…${token.slice(-4)}`;
}

/** The proxy creates the settings table at startup; before that, say so. */
function tableMissing(err: unknown): NextResponse | null {
  if ((err as { code?: string } | null)?.code !== "42P01") return null;
  return NextResponse.json(
    { error: "The settings table doesn't exist yet: start the updated proxy once, then try again." },
    { status: 503 }
  );
}

function badRequest(message: string): NextResponse {
  return NextResponse.json({ error: message }, { status: 400 });
}

function parseJson(raw: unknown): unknown {
  if (typeof raw !== "string") return null;
  try {
    return JSON.parse(raw);
  } catch {
    return null;
  }
}

/** The finished week's final reading with the tokens recorded up to it, or null. */
async function previousWeek(raw: unknown): Promise<ClaudeCodePreviousWeek | null> {
  const saved = parseJson(raw) as { resets_at?: unknown; utilization?: unknown; seen_at?: unknown } | null;
  if (typeof saved?.resets_at !== "string" || typeof saved.utilization !== "number" || typeof saved.seen_at !== "string") {
    return null;
  }
  const { rows } = await pool.query(
    `SELECT COALESCE(SUM(tok_in + tok_out), 0)::bigint AS tokens
     FROM claude_code_token_usage
     WHERE bucket_start >= $1::timestamptz - interval '7 days'
       AND bucket_start < $1::timestamptz
       AND bucket_start <= $2::timestamptz`,
    [saved.resets_at, saved.seen_at]
  );
  return { resets_at: saved.resets_at, utilization: saved.utilization, tokens: Number(rows[0].tokens) };
}

async function info(): Promise<NextResponse> {
  const { rows } = await pool.query(
    "SELECT key, value, updated_at FROM settings WHERE key = ANY($1)",
    [[TOKEN_KEY, STATUS_KEY, STATUSLINE_KEY, PREVIOUS_WEEK_KEY]]
  );
  const token = rows.find((r) => r.key === TOKEN_KEY);
  const status = parseJson(rows.find((r) => r.key === STATUS_KEY)?.value);
  const statusline = parseJson(rows.find((r) => r.key === STATUSLINE_KEY)?.value);
  const value = typeof token?.value === "string" ? token.value.trim() : "";

  let previous: ClaudeCodePreviousWeek | null = null;
  let tokenBuckets: { bucket_start: string; tok_in: number; tok_out: number }[] = [];
  try {
    const bucketRes = await pool.query(
      `SELECT bucket_start,
              COALESCE(SUM(tok_in), 0)::bigint AS tok_in,
              COALESCE(SUM(tok_out), 0)::bigint AS tok_out
       FROM claude_code_token_usage
       WHERE bucket_start >= now() - interval '8 days'
       GROUP BY bucket_start
       ORDER BY bucket_start ASC`
    );
    tokenBuckets = bucketRes.rows.map((r) => ({
      bucket_start: r.bucket_start instanceof Date ? r.bucket_start.toISOString() : String(r.bucket_start),
      tok_in: Number(r.tok_in) || 0,
      tok_out: Number(r.tok_out) || 0,
    }));
    previous = await previousWeek(rows.find((r) => r.key === PREVIOUS_WEEK_KEY)?.value);
  } catch (err) {
    // Table is created by the proxy at startup; keep serving the rest of the page until then.
    if ((err as { code?: string } | null)?.code !== "42P01") throw err;
  }

  return NextResponse.json({
    token: value
      ? { saved: true, masked: mask(value), saved_at: token.updated_at }
      : { saved: false, masked: null, saved_at: null },
    status,
    statusline,
    token_buckets: tokenBuckets,
    previous_week: previous,
  });
}

export async function GET() {
  try {
    return await info();
  } catch (err) {
    const missing = tableMissing(err);
    if (missing) return missing;
    throw err;
  }
}

export async function PUT(request: Request) {
  let body: unknown;
  try {
    body = await request.json();
  } catch {
    return badRequest("Expected a JSON body: {\"token\": \"…\"}");
  }
  const raw = (body as { token?: unknown } | null)?.token;
  const token = typeof raw === "string" ? raw.trim() : "";
  if (!token) return badRequest("Paste the token printed by `claude setup-token`.");
  if (/\s/.test(token)) return badRequest("The token must be a single line with no spaces.");
  if (token.length > MAX_TOKEN_LENGTH) return badRequest("That is too long to be a Claude Code token.");
  if (token.startsWith("sk-ant-api") || token.startsWith("sk-ant-admin")) {
    return badRequest(
      "That is an API key. Run `claude setup-token` for a subscription token (sk-ant-oat01-…)."
    );
  }
  try {
    await pool.query(
      `INSERT INTO settings (key, value, updated_at) VALUES ($1, $2, now())
       ON CONFLICT (key) DO UPDATE SET value = EXCLUDED.value, updated_at = EXCLUDED.updated_at`,
      [TOKEN_KEY, token]
    );
    return await info();
  } catch (err) {
    const missing = tableMissing(err);
    if (missing) return missing;
    throw err;
  }
}

export async function DELETE() {
  try {
    await pool.query("DELETE FROM settings WHERE key = $1", [TOKEN_KEY]);
    return await info();
  } catch (err) {
    const missing = tableMissing(err);
    if (missing) return missing;
    throw err;
  }
}
