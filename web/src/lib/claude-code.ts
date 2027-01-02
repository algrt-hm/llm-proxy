import type { ClaudeCodePreviousWeek, ClaudeCodeStatus, ClaudeCodeStatusline, ClaudeCodeTokenBucket } from "./types";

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

const HOUR_MS = 3_600_000;
const DAY_MS = 24 * HOUR_MS;
// Within ±5 percentage points of elapsed time counts as on pace.
const PACE_BAND = 0.05;

// Readings are whole percents, so below this they say too little about how many
// tokens make up 1% (same threshold as the proxy's _MIN_CALIBRATION_UTILIZATION).
export const MIN_CALIBRATION_UTILIZATION = 0.02;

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

export type PaceStatus = "under" | "on_pace" | "over" | "at_limit";

export interface WindowPace {
  durationMs: number;
  remainingMs: number;
  /** Fraction of the window elapsed (0..1), i.e. pro-rata target utilization. */
  elapsed: number;
  /** Actual utilization minus elapsed fraction (-1..1). */
  delta: number;
  status: PaceStatus;
  /** Even-pace rate per unit (100/7 %/day for 7d, 20 %/h for 5h). */
  baselinePerUnit: number;
  /** Remaining quota per unit until reset, or null when < 1 unit remains. */
  budgetPerUnit: number | null;
  /** Ratio of remaining budget rate to even baseline, or null when < 1 unit remains. */
  budgetMultiplier: number | null;
  /** Remaining quota percentage (0..100). */
  remainingPct: number;
  unit: "day" | "h";
}

export interface TokenIntensity {
  tokensToday: number;
  minutesToday: number;
  todayTokPerMin: number;
  tokensInWindow: number;
  /** The window's current utilization (0..1), or null when unknown. */
  utilization: number | null;
  /** Non-cached tokens per 1% of quota: from this window once >= 2% is used, else from the previous week, else null. */
  tokPerPct: number | null;
  /** The previous week, when tokPerPct comes from it. */
  calibratedFrom: ClaudeCodePreviousWeek | null;
  /** Implied tok/min for even pro-rata pace across the full window. */
  evenTokPerMin: number | null;
  /** Implied tok/min from now until reset to reach 100% (null when < 1h remains or uncalibrated). */
  targetTokPerMin: number | null;
  /** Multiplier of targetTokPerMin relative to todayTokPerMin. */
  targetMultiplierVsToday: number | null;
  /** Multiplier of evenTokPerMin relative to todayTokPerMin. */
  evenMultiplierVsToday: number | null;
}

export function localMidnightMs(now: number = Date.now()): number {
  const d = new Date(now);
  d.setHours(0, 0, 0, 0);
  return d.getTime();
}

export function computeTokenIntensity(
  buckets: ClaudeCodeTokenBucket[],
  w: MergedWindow | null,
  now: number = Date.now(),
  todayStartMs: number = localMidnightMs(now),
  previousWeek: ClaudeCodePreviousWeek | null = null
): TokenIntensity | null {
  if (!buckets || buckets.length === 0) return null;

  const minutesToday = Math.max(1, (now - todayStartMs) / 60_000);
  let tokensToday = 0;
  for (const b of buckets) {
    const ts = timestampMs(b.bucket_start);
    if (ts >= todayStartMs && ts <= now) {
      tokensToday += Math.max(0, b.tok_in) + Math.max(0, b.tok_out);
    }
  }
  const todayTokPerMin = tokensToday / minutesToday;

  let tokensInWindow = 0;
  let tokPerPct: number | null = null;
  let calibratedFrom: ClaudeCodePreviousWeek | null = null;
  let evenTokPerMin: number | null = null;
  let targetTokPerMin: number | null = null;

  if (w && w.resets_at !== null) {
    const durationMs = windowDurationMs(w.name);
    const resetsMs = timestampMs(w.resets_at);
    const remainingMs = resetsMs - now;
    if (durationMs !== null && remainingMs > 0 && remainingMs <= durationMs * 1.05) {
      const windowStartMs = resetsMs - durationMs;
      for (const b of buckets) {
        const ts = timestampMs(b.bucket_start);
        if (ts >= windowStartMs && ts <= now) {
          tokensInWindow += Math.max(0, b.tok_in) + Math.max(0, b.tok_out);
        }
      }
      const usedPct = w.utilization !== null ? Math.min(100, w.utilization * 100) : null;
      if (usedPct !== null && w.utilization! >= MIN_CALIBRATION_UTILIZATION) {
        if (tokensInWindow > 0) tokPerPct = tokensInWindow / usedPct;
      } else if (
        usedPct !== null &&
        w.name === "seven_day" &&
        previousWeek &&
        previousWeek.tokens > 0 &&
        previousWeek.utilization >= MIN_CALIBRATION_UTILIZATION
      ) {
        tokPerPct = previousWeek.tokens / Math.min(100, previousWeek.utilization * 100);
        calibratedFrom = previousWeek;
      }
      if (usedPct !== null && tokPerPct !== null) {
        evenTokPerMin = (tokPerPct * 100) / (durationMs / 60_000);
        const remainingMin = remainingMs / 60_000;
        if (remainingMin >= 60) {
          const remainingPct = Math.max(0, 100 - usedPct);
          targetTokPerMin = (tokPerPct * remainingPct) / remainingMin;
        }
      }
    }
  }

  return {
    tokensToday,
    minutesToday,
    todayTokPerMin,
    tokensInWindow,
    utilization: w?.utilization ?? null,
    tokPerPct,
    calibratedFrom,
    evenTokPerMin,
    targetTokPerMin,
    targetMultiplierVsToday: todayTokPerMin > 0 && targetTokPerMin !== null ? targetTokPerMin / todayTokPerMin : null,
    evenMultiplierVsToday: todayTokPerMin > 0 && evenTokPerMin !== null ? evenTokPerMin / todayTokPerMin : null,
  };
}

export function formatCompactTok(n: number): string {
  if (n >= 1_000_000) return `${(n / 1_000_000).toFixed(1).replace(/\.0$/, "")}M`;
  if (n >= 1_000) return `${(n / 1_000).toFixed(1).replace(/\.0$/, "")}K`;
  return Math.round(n).toString();
}

export function formatMultiplier(mult: number): string {
  if (mult >= 100) return `${Math.round(mult)}×`;
  if (mult >= 10) return `${mult.toFixed(1).replace(/\.0$/, "")}×`;
  const m = mult.toFixed(1).replace(/\.0$/, "");
  const pct = Math.round((mult - 1) * 100);
  if (pct === 0) return "1×";
  return pct > 0 ? `${m}× (+${pct}%)` : `${m}× (−${Math.abs(pct)}%)`;
}

export function formatTokenIntensityLine(ti: TokenIntensity): string {
  const parts = [`Today: ${formatCompactTok(ti.todayTokPerMin)} tok/min avg (${formatCompactTok(ti.tokensToday)} tok)`];
  if (ti.targetTokPerMin !== null) {
    const mult = ti.targetMultiplierVsToday !== null ? ` (${formatMultiplier(ti.targetMultiplierVsToday)} today)` : "";
    parts.push(`~${formatCompactTok(ti.targetTokPerMin)} tok/min to finish at 100%${mult}`);
  }
  if (ti.evenTokPerMin !== null) {
    const mult = ti.evenMultiplierVsToday !== null ? ` (${formatMultiplier(ti.evenMultiplierVsToday)})` : "";
    parts.push(`~${formatCompactTok(ti.evenTokPerMin)} tok/min even pace${mult}`);
  } else if (ti.tokPerPct === null && ti.tokensInWindow > 0) {
    const used = ti.utilization !== null ? ` (now ${Math.round(ti.utilization * 100)}%)` : "";
    parts.push(`target shown once ${MIN_CALIBRATION_UTILIZATION * 100}% of the week is used${used}`);
  }
  if (ti.calibratedFrom) {
    const ended = new Date(ti.calibratedFrom.resets_at).toLocaleDateString("en-GB", { day: "numeric", month: "short" });
    parts.push(`estimated from the week to ${ended}`);
  }
  return parts.join(" · ");
}

export function timestampMs(iso: string | null | undefined): number {
  if (!iso) return 0;
  const ms = new Date(iso).getTime();
  return Number.isFinite(ms) ? ms : 0;
}

export function windowDurationMs(name: string): number | null {
  if (name === "five_hour") return 5 * HOUR_MS;
  if (name === "seven_day" || name.startsWith("seven_day_")) return 7 * DAY_MS;
  return null;
}

export function computeWindowPace(w: MergedWindow, now: number = Date.now()): WindowPace | null {
  if (w.utilization === null || w.resets_at === null) return null;
  const durationMs = windowDurationMs(w.name);
  if (durationMs === null) return null;
  const remainingMs = timestampMs(w.resets_at) - now;
  if (remainingMs <= 0 || remainingMs > durationMs * 1.05) return null;

  const elapsed = Math.min(1, Math.max(0, 1 - remainingMs / durationMs));
  const u = Math.min(1, Math.max(0, w.utilization));
  const delta = u - elapsed;

  let status: PaceStatus;
  if (w.status === "rejected" || u >= 1) {
    status = "at_limit";
  } else if (delta > PACE_BAND) {
    status = "over";
  } else if (delta < -PACE_BAND) {
    status = "under";
  } else {
    status = "on_pace";
  }

  const unit: "day" | "h" = durationMs >= DAY_MS ? "day" : "h";
  const unitMs = unit === "day" ? DAY_MS : HOUR_MS;
  const remainingUnits = remainingMs / unitMs;
  const totalUnits = durationMs / unitMs;
  const baselinePerUnit = 100 / totalUnits;
  const remainingPct = Math.max(0, (1 - u) * 100);
  const budgetPerUnit = remainingUnits >= 1 ? remainingPct / remainingUnits : null;
  const budgetMultiplier = budgetPerUnit !== null ? budgetPerUnit / baselinePerUnit : null;

  return {
    durationMs,
    remainingMs,
    elapsed,
    delta,
    status,
    baselinePerUnit,
    budgetPerUnit,
    budgetMultiplier,
    remainingPct,
    unit,
  };
}

function fmtDecimal(n: number): string {
  return n >= 100 ? "100" : n.toFixed(1).replace(/\.0$/, "");
}

export function formatRemainingDuration(ms: number): string {
  if (ms >= DAY_MS) {
    return `${fmtDecimal(ms / DAY_MS)}d`;
  }
  if (ms >= HOUR_MS) {
    return `${fmtDecimal(ms / HOUR_MS)}h`;
  }
  return `${Math.max(1, Math.round(ms / 60_000))}m`;
}

export function formatPaceBadge(pace: WindowPace): string {
  if (pace.status === "at_limit") return "at limit";
  const pts = Math.round(pace.delta * 100);
  const signed = pts > 0 ? `+${pts}` : pts < 0 ? `−${Math.abs(pts)}` : "0";
  if (pace.status === "over") return `${signed} pts · ease off`;
  if (pace.status === "under") return `${signed} pts · room for more`;
  return pts === 0 ? "on pace" : `${signed} pts · on pace`;
}

export function formatPaceDetail(pace: WindowPace): string {
  const remaining = formatRemainingDuration(pace.remainingMs);
  if (pace.status === "at_limit") {
    return `Limit reached · ${remaining} until reset`;
  }
  const base = fmtDecimal(pace.baselinePerUnit);
  if (pace.budgetPerUnit !== null && pace.budgetMultiplier !== null) {
    const rate = fmtDecimal(pace.budgetPerUnit);
    const mult = fmtDecimal(pace.budgetMultiplier);
    const verb = pace.status === "over" ? "left" : "available";
    return `${rate}%/${pace.unit} ${verb} (vs ${base}%/${pace.unit} even · ${mult}×) · ${remaining} left`;
  }
  return `${Math.round(pace.remainingPct)}% left over ${remaining} (even pace is ${base}%/${pace.unit})`;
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
