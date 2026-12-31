import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

// The proxy holds the provider keys, so it asks them.
const BALANCES_URL = new URL("/balances", process.env.LLM_PROXY_URL || "http://localhost:6969");
// Longer than the proxy gives each provider (10 s), so a slow one is reported by name.
const TIMEOUT_MS = 15_000;

export async function GET() {
  try {
    const res = await fetch(BALANCES_URL, { cache: "no-store", signal: AbortSignal.timeout(TIMEOUT_MS) });
    if (res.status === 404) {
      return NextResponse.json(
        { error: "The running proxy has no /balances endpoint. Restart it with the current version." },
        { status: 502 }
      );
    }
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    return NextResponse.json(await res.json());
  } catch (err) {
    console.error("Could not get balances from the proxy:", err);
    return NextResponse.json({ error: `Could not get balances from the proxy at ${BALANCES_URL.origin}.` }, { status: 502 });
  }
}
