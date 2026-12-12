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

export function successRate(ok: number, total: number): string {
  if (total === 0) return "—";
  // Rounding would show 99.5%+ as 100% and under 0.5% as 0%; keep those two
  // for "no failures" and "no successes".
  if (ok < total && (ok / total) * 100 >= 99.5) return "<100%";
  if (ok > 0 && (ok / total) * 100 < 0.5) return ">0%";
  return `${((ok / total) * 100).toFixed(0)}%`;
}
