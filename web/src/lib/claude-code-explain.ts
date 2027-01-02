import {
  MIN_CALIBRATION_UTILIZATION,
  WINDOW_LABELS,
  computeWindowPace,
  formatCompactTok,
  formatPaceBadge,
  formatWindowPill,
  timestampMs,
  type MergedWindow,
  type TokenIntensity,
  type WindowPace,
} from "./claude-code.ts";

export interface ExplanationItem {
  term: string;
  text: string;
}

export interface UsageExplanation {
  summary: string | null;
  sections: { title: string; items: ExplanationItem[] }[];
}

/** One decimal place, without a trailing ".0". */
function num(n: number): string {
  return n.toFixed(1).replace(/\.0$/, "");
}

function plural(n: string, unit: string): string {
  return `${n} ${unit}${n === "1" ? "" : "s"}`;
}

function durationWords(ms: number): string {
  const minutes = ms / 60_000;
  if (minutes >= 1440) return plural(num(minutes / 1440), "day");
  if (minutes >= 60) return plural(num(minutes / 60), "hour");
  return plural(String(Math.max(1, Math.round(minutes))), "minute");
}

/** "8 Jan at 11:00", in the viewer's time zone. */
export function shortDateTime(ms: number): string {
  const d = new Date(ms);
  const day = d.toLocaleDateString("en-GB", { day: "numeric", month: "short" });
  const time = d.toLocaleTimeString("en-GB", { hour: "2-digit", minute: "2-digit" });
  return `${day} at ${time}`;
}

function summarise(w: MergedWindow, pace: WindowPace): string {
  const allowance =
    w.name === "seven_day" ? "this week's allowance" : `the ${WINDOW_LABELS[w.name] ?? w.name} allowance`;
  const reset = shortDateTime(timestampMs(w.resets_at));
  if (pace.status === "at_limit") return `You've reached the limit of ${allowance}. It resets on ${reset}.`;
  const verdict = {
    under: "so you have room to use more",
    on_pace: "so you're about on pace",
    over: "so you're on course to run out before it resets",
  }[pace.status];
  const used = Math.round(w.utilization! * 100);
  return `You've used ${used}% of ${allowance}. Steady use would be at about ${Math.round(pace.elapsed * 100)}% by now, ${verdict}.`;
}

function budgetItem(pace: WindowPace): ExplanationItem {
  const left = `${Math.round(pace.remainingPct)}%`;
  const time = durationWords(pace.remainingMs);
  if (pace.budgetPerUnit === null || pace.budgetMultiplier === null) {
    return { term: `${left} left`, text: `You can use the remaining ${left} over the ${time} until the reset.` };
  }
  const unit = pace.unit === "day" ? "a day" : "an hour";
  const rate = num(pace.budgetPerUnit);
  const even = num(pace.baselinePerUnit);
  const mult = num(pace.budgetMultiplier);
  let advice = "so carrying on at an even pace will last until the reset";
  if (mult !== "1") {
    advice =
      pace.budgetMultiplier > 1
        ? `so you can go at about ${mult}× the even pace from here without hitting the limit`
        : `so you'd need to keep to about ${mult}× the even pace to last until the reset`;
  }
  return {
    term: `${rate}%/${pace.unit} ${pace.status === "over" ? "left" : "available"}`,
    text: `You have ${left} left and ${time} to use it in, which is ${rate}% ${unit}. Spreading the whole allowance evenly would be ${even}% ${unit}, ${advice}.`,
  };
}

function windowItems(w: MergedWindow, pace: WindowPace): ExplanationItem[] {
  const resetMs = timestampMs(w.resets_at);
  const elapsed = Math.round(pace.elapsed * 100);
  const started = shortDateTime(resetMs - pace.durationMs);
  const items: ExplanationItem[] = [
    {
      term: formatWindowPill(w.status, w.utilization),
      text: `How much of this limit your subscription has used. The window started on ${started} and resets on ${shortDateTime(resetMs)}.`,
    },
    {
      term: `Pro rata ${elapsed}%`,
      text: `${elapsed}% of the window has passed, so perfectly even use would be at ${elapsed}%. The vertical marker on the bar shows that point.`,
    },
  ];
  if (pace.status === "at_limit") {
    items.push({
      term: formatPaceBadge(pace),
      text: `The limit has been reached. It resets in ${durationWords(pace.remainingMs)}.`,
    });
    return items;
  }
  const points = Math.abs(Math.round(pace.delta * 100));
  const distance =
    points === 0
      ? "You're level with even pace."
      : `You're ${plural(String(points), "percentage point")} ${pace.delta < 0 ? "below" : "above"} even pace.`;
  items.push({
    term: formatPaceBadge(pace),
    text: pace.status === "on_pace" ? `${distance} Within 5 points either way counts as on pace.` : distance,
  });
  items.push(budgetItem(pace));
  return items;
}

function tokenItems(ti: TokenIntensity): ExplanationItem[] {
  const items: ExplanationItem[] = [
    {
      term: `${formatCompactTok(ti.todayTokPerMin)} tok/min avg (${formatCompactTok(ti.tokensToday)} tok)`,
      text: `Claude Code has used ${formatCompactTok(ti.tokensToday)} tokens since midnight. The average covers every minute since then, including when you weren't using it, so your rate while working is higher. Text Claude re-read from its cache isn't counted.`,
    },
  ];
  if (ti.targetTokPerMin !== null) {
    const versus =
      ti.targetMultiplierVsToday !== null ? `, ${num(ti.targetMultiplierVsToday)}× today's average` : "";
    items.push({
      term: `~${formatCompactTok(ti.targetTokPerMin)} tok/min to finish at 100%`,
      text: `The average you'd need from now until the reset, day and night, to use the whole allowance${versus}.`,
    });
  }
  if (ti.evenTokPerMin !== null) {
    items.push({
      term: `~${formatCompactTok(ti.evenTokPerMin)} tok/min even pace`,
      text: "The average that would use exactly 100% if kept up for the whole week.",
    });
  }
  const threshold = `${MIN_CALIBRATION_UTILIZATION * 100}%`;
  if (ti.tokPerPct !== null) {
    const perPct = `${formatCompactTok(ti.tokPerPct)} tokens per 1%`;
    items.push({
      term: `~${perPct}`,
      text: ti.calibratedFrom
        ? `What these rates are based on. It comes from the week to ${shortDateTime(timestampMs(ti.calibratedFrom.resets_at))}, until ${threshold} of this week is used.`
        : "What these rates are based on: the tokens recorded this week divided by the percentage used.",
    });
  } else if (ti.tokensInWindow > 0) {
    items.push({
      term: `Target shown once ${threshold} of the week is used`,
      text: "This will be the tokens per minute needed to use the full allowance by the reset. Before then the percentage is too coarse for a fair estimate.",
    });
  }
  return items;
}

/**
 * The usage card in plain English, from the same figures the card shows.
 * Windows that have reset or have no percentage are left out; null when there
 * is nothing to explain.
 */
export function explainUsage(
  windows: MergedWindow[],
  intensity: TokenIntensity | null,
  now: number = Date.now()
): UsageExplanation | null {
  const active = windows.flatMap((w) => {
    const pace = computeWindowPace(w, now);
    return pace ? [{ w, pace }] : [];
  });
  if (active.length === 0 && !intensity) return null;

  const sections = active.map(({ w, pace }) => ({
    title: WINDOW_LABELS[w.name] ?? w.name,
    items: windowItems(w, pace),
  }));
  if (intensity) {
    sections.push({
      title: "Tokens today",
      items: [
        ...tokenItems(intensity),
        {
          term: "What's counted",
          text: "The percentages cover your whole subscription, but tokens are only counted on machines that report here. If you use Claude elsewhere, any token target will come out too low.",
        },
      ],
    });
  }

  // A limit that has been reached matters most, then the weekly one.
  const main =
    active.find(({ pace }) => pace.status === "at_limit") ??
    active.find(({ w }) => w.name === "seven_day") ??
    active[0];
  return { summary: main ? summarise(main.w, main.pace) : null, sections };
}
