import { Fragment } from "react";
import {
  formatTick,
  type LatencyScale,
  linearTicks,
  MIN_POINTS_FOR_PERCENTILES,
} from "@/components/LatencyScatter";
import ProviderBadge from "@/components/ProviderBadge";
import {
  effortLabel,
  EFFORTS,
  LATENCY_BAR_COLOR,
  LATENCY_BAR_FEW_OPACITY,
  REASONING_BAR_COLORS,
  REASONING_LABELS,
} from "@/lib/constants";
import type { LatencySeries, ReasoningReported } from "@/lib/types";
import { formatLatency } from "@/lib/utils";

function effortRank(effort: string | null): number {
  const rank = (EFFORTS as readonly string[]).indexOf(effort ?? "");
  return rank === -1 ? EFFORTS.length : rank;
}

const REASONING_ORDER = Object.keys(REASONING_LABELS) as ReasoningReported[];

function reasoningRank(reasoning: ReasoningReported | null): number {
  return reasoning === null ? -1 : REASONING_ORDER.indexOf(reasoning);
}

function barColor(s: LatencySeries): string {
  return s.reasoning ? REASONING_BAR_COLORS[s.reasoning] : LATENCY_BAR_COLOR;
}

// One group per model, its efforts in order. The model with the most requests,
// across all its bars, comes first.
export function groupByModel<
  T extends Pick<LatencySeries, "model" | "effort" | "n"> & {
    provider: string | null;
    reasoning?: ReasoningReported | null;
  },
>(series: T[]): T[][] {
  const groups = new Map<string, T[]>();
  for (const s of series) {
    const key = `${s.provider}/${s.model ?? ""}`;
    groups.set(key, [...(groups.get(key) ?? []), s]);
  }
  const requests = (group: T[]) => group.reduce((sum, s) => sum + s.n, 0);
  return [...groups.values()]
    .map((group) =>
      group.sort(
        (a, b) =>
          effortRank(a.effort) - effortRank(b.effort) ||
          reasoningRank(a.reasoning ?? null) - reasoningRank(b.reasoning ?? null)
      )
    )
    .sort((a, b) => requests(b) - requests(a));
}

// Space right of the plot, for the longest bar's value.
const VALUE_WIDTH = "3.5rem";

/** Where a latency falls along the plot, 0 to 1, and the ticks to draw. */
function barScale(min: number, max: number, scale: LatencyScale) {
  if (scale === "linear") {
    return {
      position: (ms: number) => ms / max,
      ticks: linearTicks(max).filter((tick) => tick <= max),
    };
  }
  // Log bars have no zero to start from: they start at the power of ten below
  // the fastest mean, with some slack so that one just above it still shows.
  const lo = Math.floor(Math.log10(Math.max(min, 1) * 0.9));
  const hi = Math.max(Math.log10(max), lo + 1);
  const ticks: number[] = [];
  for (let e = lo; e <= hi; e++) {
    ticks.push(...[1, 3].map((m) => m * Math.pow(10, e)).filter((tick) => Math.log10(tick) <= hi));
  }
  return { position: (ms: number) => (Math.log10(Math.max(ms, 1)) - lo) / (hi - lo), ticks };
}

/** Mean latency per model and requested effort (and reasoning, when split by it). Series without an effort (embeddings, non-LLM APIs) are left out. */
export default function MeanLatencyBars({
  series,
  scale,
}: {
  series: LatencySeries[];
  scale: LatencyScale;
}) {
  const withEffort = series.filter((s) => s.effort !== null);
  if (withEffort.length === 0) return null;
  const means = withEffort.map((s) => s.mean);
  const { position, ticks } = barScale(Math.min(...means), Math.max(...means, 1), scale);
  const left = (ms: number) => `calc((100% - ${VALUE_WIDTH}) * ${position(ms)})`;
  const reasoningShown = REASONING_ORDER.filter((r) => withEffort.some((s) => s.reasoning === r));
  const anyFew = withEffort.some((s) => s.n < MIN_POINTS_FOR_PERCENTILES);

  return (
    <div className="border rounded-lg p-4 mt-4 mb-6">
      <div className="flex flex-wrap items-baseline justify-between gap-x-4 gap-y-1 mb-3">
        <h2 className="text-sm font-medium text-zinc-700">
          Mean latency by model, effort and reasoning{" "}
          <span className="font-normal text-zinc-500">({scale} scale)</span>
        </h2>
        <div className="flex flex-wrap gap-x-4 gap-y-1 text-xs text-zinc-500">
          {reasoningShown.map((r) => (
            <span key={r} className="flex items-center gap-1.5">
              <span className="inline-block h-2.5 w-4 rounded-r" style={{ background: REASONING_BAR_COLORS[r] }} />
              {REASONING_LABELS[r]}
            </span>
          ))}
          {anyFew && <span>Lighter: fewer than {MIN_POINTS_FOR_PERCENTILES} requests</span>}
        </div>
      </div>
      <div className="max-h-[32rem] overflow-y-auto">
        <table className="w-full text-xs">
          <thead className="sticky top-0 z-10 bg-white">
            <tr>
              <th><span className="sr-only">Model (out)</span></th>
              <th><span className="sr-only">Effort (in)</span></th>
              {reasoningShown.length > 0 && <th><span className="sr-only">Reasoning (out)</span></th>}
              <th className="relative h-5 font-normal text-zinc-500">
                <span className="sr-only">Mean latency</span>
                {ticks.map((tick) => (
                  <span
                    key={tick}
                    aria-hidden
                    className="absolute top-0 -translate-x-1/2"
                    style={{ left: left(tick) }}
                  >
                    {formatTick(tick)}
                  </span>
                ))}
              </th>
              <th><span className="sr-only">Requests</span></th>
            </tr>
          </thead>
          <tbody>
            {groupByModel(withEffort).map((group, g) => (
              <Fragment key={`${group[0].provider}/${group[0].model ?? ""}`}>
                {group.map((s, i) => (
                  <tr
                    key={`${s.effort}/${s.reasoning ?? ""}`}
                    className="hover:bg-zinc-50"
                    title={`${s.provider} ${s.model ?? ""} (effort: ${effortLabel(s.effort ?? "")})${s.reasoning ? `, ${REASONING_LABELS[s.reasoning]}` : ""}: mean ${formatLatency(s.mean)}, σ ${formatLatency(s.stddev)}, median ${formatLatency(s.percentiles[0])}, ${s.n.toLocaleString()} ${s.n === 1 ? "request" : "requests"}`}
                  >
                    <td className={`w-px whitespace-nowrap pr-3 ${i === 0 && g > 0 ? "pt-2.5" : "pt-0.5"}`}>
                      {/* Named once per model; the other rows keep it for screen readers */}
                      <span className={i === 0 ? "flex items-center gap-2" : "sr-only"}>
                        <ProviderBadge provider={s.provider} />
                        <span className="text-zinc-700">{s.model ?? "—"}</span>
                      </span>
                    </td>
                    <td className={`w-px whitespace-nowrap pr-3 text-right text-zinc-600 ${i === 0 && g > 0 ? "pt-2.5" : "pt-0.5"}`}>
                      {s.effort === "none" ? <span className="text-zinc-400">—</span> : s.effort}
                    </td>
                    {reasoningShown.length > 0 && (
                      <td className={`w-px whitespace-nowrap pr-3 text-zinc-500 ${i === 0 && g > 0 ? "pt-2.5" : "pt-0.5"}`}>
                        {s.reasoning && REASONING_LABELS[s.reasoning]}
                      </td>
                    )}
                    <td className={`relative ${i === 0 && g > 0 ? "pt-2.5" : "pt-0.5"}`}>
                      {ticks.map((tick, t) => (
                        <span
                          key={tick}
                          className={`absolute inset-y-0 w-px ${t === 0 ? "bg-zinc-400" : "bg-zinc-200"}`}
                          style={{ left: left(tick) }}
                        />
                      ))}
                      <div className="relative flex items-center gap-1.5">
                        <div
                          className="h-3.5 shrink-0 rounded-r"
                          style={{
                            width: left(s.mean),
                            minWidth: 1,
                            background: barColor(s),
                            opacity: s.n < MIN_POINTS_FOR_PERCENTILES ? LATENCY_BAR_FEW_OPACITY : 1,
                          }}
                        />
                        <span className="tabular-nums text-zinc-700">{formatLatency(s.mean)}</span>
                      </div>
                    </td>
                    <td className={`w-px whitespace-nowrap pr-2 text-right tabular-nums text-zinc-500 ${i === 0 && g > 0 ? "pt-2.5" : "pt-0.5"}`}>
                      n = {s.n.toLocaleString()}
                    </td>
                  </tr>
                ))}
              </Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
