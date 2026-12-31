export function formatDate(iso: string | null): string {
  if (!iso) return "—";
  const d = new Date(iso);
  return d.toLocaleString("en-US", {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
    second: "2-digit",
    hour12: false,
  });
}

export function formatLatency(ms: number | null): string {
  if (ms === null) return "—";
  if (ms < 1000) return `${Math.round(ms)}ms`;
  return `${(ms / 1000).toFixed(1)}s`;
}

export function formatNumber(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1)}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1)}K`;
  return n.toString();
}

export function formatTokens(n: number): string {
  return formatNumber(n);
}

export function formatCost(usd: number): string {
  if (usd === 0) return "$0";
  if (usd >= 1) return `$${usd.toFixed(2)}`;
  if (usd >= 0.01) return `$${usd.toFixed(3)}`;
  if (usd >= 0.0001) return `$${usd.toFixed(4)}`;
  return "<$0.0001";
}

/** An account balance, to the cent: (12.5, "USD") → "$12.50". */
export function formatMoney(amount: number, currency: string): string {
  return amount.toLocaleString("en-US", { style: "currency", currency });
}

export function successRate(ok: number, total: number): string {
  if (total === 0) return "—";
  // Rounding would show 99.5%+ as 100% and under 0.5% as 0%; keep those two
  // for "no failures" and "no successes".
  if (ok < total && (ok / total) * 100 >= 99.5) return "<100%";
  if (ok > 0 && (ok / total) * 100 < 0.5) return ">0%";
  return `${((ok / total) * 100).toFixed(0)}%`;
}

/** "just now", "12 min", "3 h", "2 days": how long ago `iso` was. */
export function formatAge(iso: string, now: number = Date.now()): string {
  const minutes = Math.floor((now - new Date(iso).getTime()) / 60_000);
  if (minutes < 1) return "just now";
  if (minutes < 60) return `${minutes} min ago`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h ago`;
  return `${Math.floor(hours / 24)} days ago`;
}
