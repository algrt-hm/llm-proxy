import type { ClaudeCodeStatus, ClaudeCodeStatusline } from "./types";

export const WINDOW_LABELS: Record<string, string> = {
  five_hour: "5-hour window",
  seven_day: "7-day window",
  seven_day_opus: "7-day window (Opus)",
  seven_day_sonnet: "7-day window (Sonnet)",
  seven_day_overage_included: "7-day window (incl. extra usage)",
  overage: "Extra usage",
};

const WINDOW_ORDER = [
  "five_hour",
  "seven_day",
  "seven_day_sonnet",
  "seven_day_opus",
  "seven_day_overage_included",
  "overage",
];

// Live proxy RateLimitEvent and statusLine hook readings match to the second,
// but a small tolerance keeps same-window merging resilient to rounding drift.
export const RESET_TOLERANCE_MS = 60_000;

export interface MergedWindow {
  name: string;
  status: string | null;
  utilization: number | null;
  resets_at: string | null;
  seen_at: string;
  source: "proxy" | "statusline";
  host: string | null;
}

export function timestampMs(iso: string | null | undefined): number {
  if (!iso) return 0;
  const ms = new Date(iso).getTime();
  return Number.isFinite(ms) ? ms : 0;
}

export function windowTone(status: string | null, utilization: number | null): "green" | "amber" | "red" | "zinc" {
  if (status === "rejected" || (utilization !== null && utilization >= 1)) return "red";
  if (status === "allowed_warning" || (utilization !== null && utilization >= 0.8)) return "amber";
  if (status === "allowed" || utilization !== null) return "green";
  return "zinc";
}

export function formatWindowPill(status: string | null, utilization: number | null): string {
  const pct = utilization === null ? null : `${Math.round(utilization * 100)}% used`;
  const notable = status === "rejected" || status === "allowed_warning" ? status : null;
  if (pct !== null && notable !== null) return `${pct} · ${notable}`;
  if (pct !== null) return pct;
  return status ?? "—";
}

export function isProxyLimitRejected(status: ClaudeCodeStatus | null, now: number = Date.now()): boolean {
  const limit = status?.rate_limit;
  if (!limit || limit.status !== "rejected") return false;
  if (limit.resets_at !== null && timestampMs(limit.resets_at) <= now) return false;
  return true;
}

function windowSortKey(name: string): [number, string] {
  const idx = WINDOW_ORDER.indexOf(name);
  return [idx === -1 ? WINDOW_ORDER.length : idx, name];
}

function sameWindow(a: MergedWindow, b: MergedWindow): boolean {
  if (a.resets_at === null || b.resets_at === null) return false;
  return Math.abs(timestampMs(a.resets_at) - timestampMs(b.resets_at)) <= RESET_TOLERANCE_MS;
}

/**
 * Combine proxy RateLimitEvent windows and statusline hook windows.
 *
 * Within the same window (matching `resets_at`), merge field by field so a newer
 * statusline percentage does not hide a proxy `rejected`/`allowed_warning` status
 * and a newer proxy reading with null utilization does not drop a statusline
 * percentage. Across a reset boundary, keep the newer reading whole.
 */
export function mergeUsageWindows(
  status: ClaudeCodeStatus | null,
  statusline: ClaudeCodeStatusline | null
): MergedWindow[] {
  const merged = new Map<string, MergedWindow>();

  const consider = (candidate: MergedWindow) => {
    const existing = merged.get(candidate.name);
    if (!existing) {
      merged.set(candidate.name, candidate);
      return;
    }
    const candTs = timestampMs(candidate.seen_at);
    const prevTs = timestampMs(existing.seen_at);
    const candidateIsNewer = candTs > prevTs;
    const [newer, older] = candidateIsNewer ? [candidate, existing] : [existing, candidate];
    if (!sameWindow(newer, older)) {
      merged.set(
        candidate.name,
        candTs === prevTs && newer.utilization === null && older.utilization !== null ? older : newer
      );
      return;
    }
    merged.set(candidate.name, {
      ...newer,
      utilization: newer.utilization ?? older.utilization,
      status: newer.status ?? older.status,
    });
  };

  const limit = status?.rate_limit;
  if (limit) {
    const entries = Object.entries(limit.windows ?? {});
    if (entries.length > 0) {
      for (const [name, w] of entries) {
        consider({
          name,
          status: w.status,
          utilization: w.utilization,
          resets_at: w.resets_at,
          seen_at: limit.seen_at,
          source: "proxy",
          host: null,
        });
      }
    } else if (limit.type) {
      consider({
        name: limit.type,
        status: limit.status,
        utilization: limit.utilization,
        resets_at: limit.resets_at,
        seen_at: limit.seen_at,
        source: "proxy",
        host: null,
      });
    }
  }

  if (statusline?.windows) {
    for (const [name, w] of Object.entries(statusline.windows)) {
      consider({
        name,
        status: null,
        utilization: w.utilization,
        resets_at: w.resets_at,
        seen_at: w.seen_at ?? statusline.seen_at,
        source: "statusline",
        host: w.host ?? statusline.host ?? null,
      });
    }
  }

  return Array.from(merged.values()).sort((a, b) => {
    const [ai, an] = windowSortKey(a.name);
    const [bi, bn] = windowSortKey(b.name);
    return ai !== bi ? ai - bi : an.localeCompare(bn);
  });
}
