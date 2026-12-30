"use client";

import { useEffect, useMemo, useState } from "react";
import type { LatencyScale } from "@/components/LatencyScatter";
import { groupByModel } from "@/components/MeanLatencyBars";
import ProviderBadge from "@/components/ProviderBadge";
import SpeedScatter from "@/components/SpeedScatter";
import TimeRangeSelect from "@/components/TimeRangeSelect";
import { fetchSpeed } from "@/lib/api";
import {
  effortLabel,
  EFFORTS,
  type EffortValue,
  LATENCY_BAR_COLOR,
  LATENCY_BAR_FEW_OPACITY,
  REASONING_BAR_COLORS,
  REASONING_LABELS,
  type TimeRangeValue,
  timeRangeToSince,
} from "@/lib/constants";
import type { ReasoningReported, SpeedFit, SpeedLine, SpeedResponse, SpeedSeries } from "@/lib/types";

const SCALES: { label: string; value: LatencyScale }[] = [
  { label: "Log", value: "log" },
  { label: "Linear", value: "linear" },
];

const seriesKey = (s: SpeedSeries) => `${s.provider}/${s.model}/${s.effort ?? ""}`;

// The range reaches zero: there may be no start-up time to speak of.
const uncertain = (line: SpeedLine) => line.startup_low <= 0;

const seconds = (ms: number) => `${(ms / 1000).toFixed(1)}s`;

function startupRange(line: SpeedLine): string {
  return `${(line.startup_low / 1000).toFixed(1)} to ${seconds(line.startup_high)}`;
}

function perToken(line: SpeedLine): string {
  return `${line.per_token < 10 ? line.per_token.toFixed(1) : Math.round(line.per_token)}ms`;
}

type Fitted = SpeedSeries & { fit: SpeedFit & { line: SpeedLine } };

const hasLine = (s: SpeedSeries): s is Fitted => s.fit?.line != null;

function FitText({ series }: { series: SpeedSeries }) {
  if (!hasLine(series)) return <>regression unavailable</>;
  const { line } = series.fit;
  return (
    <span title={`Start-up time: 95% range ${startupRange(line)}`}>
      start-up <b className="font-medium text-zinc-800">{line.startup > 0 ? seconds(line.startup) : "unclear"}</b> (
      {startupRange(line)}) + <b className="font-medium text-zinc-800">{perToken(line)}</b> per token
    </span>
  );
}

/** Two bars per model and effort, each column on its own scale from zero. */
function SpeedTable({ groups, showEffort }: { groups: SpeedSeries[][]; showEffort: boolean }) {
  const fitted = groups.map((group) => group.filter(hasLine)).filter((group) => group.length > 0);
  if (fitted.length === 0) return null;
  const maxStartup = Math.max(...fitted.flat().map((s) => s.fit.line.startup), 1);
  const maxPerToken = Math.max(...fitted.flat().map((s) => s.fit.line.per_token));
  const bar = (value: number, max: number, label: string, color: string, faint = false) => (
    <div className="flex items-center gap-1.5 pr-14">
      <div
        className="h-3.5 shrink-0 rounded-r"
        style={{
          width: `${(Math.max(value, 0) / max) * 100}%`,
          minWidth: 1,
          background: color,
          opacity: faint ? LATENCY_BAR_FEW_OPACITY : 1,
        }}
      />
      <span className="tabular-nums text-zinc-700">{label}</span>
    </div>
  );
  return (
    <div className="border rounded-lg p-4 mt-4 mb-6">
      <table className="w-full text-xs">
        <thead>
          <tr className="text-left text-zinc-500">
            <th className="pb-2 pr-3 font-medium">Model (out)</th>
            {showEffort && <th className="pb-2 pr-3 font-medium text-right">Effort (in)</th>}
            <th className="pb-2 pr-3 font-medium w-[32%]">Start-up time</th>
            <th className="pb-2 pr-3 font-medium w-[32%]">Time per output token</th>
            <th className="pb-2 font-medium text-right">Requests</th>
          </tr>
        </thead>
        <tbody>
          {fitted.map((group, g) =>
            group.map((s, i) => {
              const pad = i === 0 && g > 0 && showEffort ? "pt-2.5" : "pt-0.5";
              return (
                <tr key={seriesKey(s)} className="hover:bg-zinc-50">
                  <td className={`${pad} pr-3 whitespace-nowrap`}>
                    {/* Named once per model; the other rows keep it for screen readers */}
                    <span className={i === 0 ? "flex items-center gap-2" : "sr-only"}>
                      {s.provider && <ProviderBadge provider={s.provider} />}
                      <span className="text-zinc-700">{s.model}</span>
                    </span>
                  </td>
                  {showEffort && (
                    <td className={`${pad} pr-3 text-right text-zinc-600`}>
                      {s.effort === "none" ? <span className="text-zinc-400">—</span> : s.effort}
                    </td>
                  )}
                  <td className={`${pad} pr-3`} title={`95% range: ${startupRange(s.fit.line)}`}>
                    {bar(
                      s.fit.line.startup,
                      maxStartup,
                      s.fit.line.startup > 0 ? seconds(s.fit.line.startup) : "unclear",
                      LATENCY_BAR_COLOR,
                      uncertain(s.fit.line)
                    )}
                  </td>
                  <td className={`${pad} pr-3`} title={`${Math.round(1000 / s.fit.line.per_token)} tokens per second`}>
                    {bar(s.fit.line.per_token, maxPerToken, perToken(s.fit.line), "#71717a")}
                  </td>
                  <td className={`${pad} text-right tabular-nums text-zinc-500`}>{s.n.toLocaleString()}</td>
                </tr>
              );
            })
          )}
        </tbody>
      </table>
      {fitted.flat().some((s) => uncertain(s.fit.line)) && (
        <p className="mt-2 text-xs text-zinc-500">
          Lighter: the requests don&apos;t pin the start-up time down (its 95% range reaches zero). Hover for the range.
        </p>
      )}
    </div>
  );
}

function SpeedPanel({ series, scale, wide = false }: { series: SpeedSeries; scale: LatencyScale; wide?: boolean }) {
  return (
    <div className="border rounded-lg p-4 min-w-0">
      <div className="flex items-center justify-between gap-3 mb-1">
        <div className="flex items-center gap-2 min-w-0">
          {series.provider && <ProviderBadge provider={series.provider} />}
          <h3 className="text-sm font-medium text-zinc-700 truncate" title={series.model ?? undefined}>
            {series.model ?? "All successful model calls"}
          </h3>
          {series.effort && series.effort !== "none" && (
            <span className="shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-xs text-zinc-700">{series.effort}</span>
          )}
        </div>
        <div className="text-xs text-zinc-500 shrink-0">
          {series.n.toLocaleString()} {series.n === 1 ? "request" : "requests"}
        </div>
      </div>
      <div className="text-xs text-zinc-500 mb-2">
        <FitText series={series} />
      </div>
      <SpeedScatter series={series} scale={scale} width={wide ? 1140 : 560} height={wide ? 400 : 250} />
    </div>
  );
}

/** Which regressions were left out, and why. */
function OmittedNote({ groups, minRequests }: { groups: SpeedSeries[][]; minRequests: number }) {
  const reasons: { omitted: SpeedFit["omitted"]; text: string }[] = [
    { omitted: "too_few", text: `Too few requests: a regression needs at least ${minRequests}.` },
    {
      omitted: "not_significant",
      text: "Not statistically significant: the requests are too few or too scattered to show that longer output takes longer (Kendall's test, p < 0.05 needed).",
    },
    { omitted: "same_length", text: "Every answer was the same length, so there is no slope to measure." },
  ];
  if (groups.flat().every(hasLine)) return null;
  return (
    <section className="mt-8 border-t pt-4 text-xs text-zinc-500 space-y-3" aria-label="Regressions left out">
      <h2 className="text-sm font-medium text-zinc-700">Regressions left out</h2>
      {reasons.map(({ omitted, text }) => {
        const left = groups
          .map((group) => group.filter((s) => s.fit?.omitted === omitted))
          .filter((group) => group.length > 0);
        if (left.length === 0) return null;
        return (
          <div key={omitted}>
            <p className="text-zinc-600">{text}</p>
            <ul className="mt-1 flex flex-wrap gap-x-4 gap-y-0.5">
              {left.map((group) => (
                <li key={`${group[0].provider}/${group[0].model}`}>
                  <span className="font-mono">{group[0].model ?? "all calls"}</span>{" "}
                  {group
                    .map((s) => {
                      const p = s.fit?.p_value != null ? `, p = ${s.fit.p_value.toFixed(2)}` : "";
                      return `${s.effort ? `${effortLabel(s.effort)} ` : ""}(n = ${s.n.toLocaleString()}${p})`;
                    })
                    .join(", ")}
                </li>
              ))}
            </ul>
          </div>
        );
      })}
    </section>
  );
}

export default function SpeedPage() {
  const [timeRange, setTimeRange] = useState<TimeRangeValue>("30d");
  const [scale, setScale] = useState<LatencyScale>("log");
  // On by default, as on the latency page: a model at two efforts is in effect two models.
  const [byEffort, setByEffort] = useState(true);
  const [effort, setEffort] = useState<EffortValue | "">("");
  const [reasoning, setReasoning] = useState<ReasoningReported | "">("");
  const [data, setData] = useState<SpeedResponse | null>(null);

  useEffect(() => {
    const controller = new AbortController();
    setData(null);
    fetchSpeed(
      {
        since: timeRangeToSince(timeRange),
        by_effort: byEffort ? "1" : undefined,
        effort: effort || undefined,
        reasoning: reasoning || undefined,
      },
      controller.signal
    )
      .then(setData)
      .catch((err) => {
        if (err.name !== "AbortError") console.error(err);
      });
    return () => controller.abort();
  }, [timeRange, byEffort, effort, reasoning]);

  const all = useMemo<SpeedSeries | null>(() => {
    if (!data || data.series.length === 0) return null;
    const points = data.series.flatMap((s) => s.points);
    return { provider: null, model: null, effort: null, n: points.length, fit: data.all_fit, points };
  }, [data]);
  const groups = useMemo(() => groupByModel(data?.series ?? []), [data]);
  // Without a regression there is no plot, only a mention in the note, unless the proxy couldn't be asked.
  const plotted = (s: SpeedSeries) => s.fit === null || hasLine(s);
  const panels = groups.flat().filter(plotted);
  const select = "border rounded px-2 py-1 text-xs bg-white";

  return (
    <div>
      <div className="flex items-center justify-between gap-x-4 mb-2">
        <h1 className="text-xl font-semibold">Speed</h1>
        <div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-2">
          <label className="flex items-center gap-1.5 text-xs text-zinc-600 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={byEffort}
              onChange={(e) => setByEffort(e.target.checked)}
              className="rounded accent-zinc-900"
            />
            Split by effort
          </label>
          <label
            className="flex items-center gap-1.5 text-xs text-zinc-600"
            title="Effort level as requested or, when none was sent, the model's own default. no level: reasoning was off, or the model has no levels"
          >
            <span className="text-zinc-400">Effort (in):</span>
            <select value={effort} onChange={(e) => setEffort(e.target.value as EffortValue | "")} className={select}>
              <option value="">All</option>
              {EFFORTS.map((value) => (
                <option key={value} value={value}>
                  {effortLabel(value)}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-1.5 text-xs text-zinc-600">
            <span className="text-zinc-400">Reasoning (out):</span>
            <select
              value={reasoning}
              onChange={(e) => setReasoning(e.target.value as ReasoningReported | "")}
              className={select}
            >
              <option value="">All</option>
              {Object.entries(REASONING_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <div className="flex gap-1">
            {SCALES.map((option) => (
              <button
                key={option.value}
                onClick={() => setScale(option.value)}
                className={`px-3 py-1 text-xs rounded ${
                  scale === option.value ? "bg-zinc-900 text-white" : "bg-zinc-100 text-zinc-600 hover:bg-zinc-200"
                }`}
              >
                {option.label}
              </button>
            ))}
          </div>
          <TimeRangeSelect value={timeRange} onChange={setTimeRange} />
        </div>
      </div>

      {data && <SpeedTable groups={groups} showEffort={data.series.some((s) => s.effort !== null)} />}

      <p className="text-sm text-zinc-500 mb-3">
        One dot per successful LLM request (embeddings excluded). Each line splits latency into a start-up time (○, where
        it meets zero tokens) and a time per output token, reasoning included. It follows the typical request, so a few
        very slow ones don&apos;t move it, and is left out, with its plot, unless statistically significant (see the note at the bottom). Start-up includes reading the prompt.
        Click a dot to open its trace.
      </p>

      {data && data.min_requests === null && (
        <p className="text-sm text-amber-700 mb-3">
          Regressions are missing: the proxy, which works them out, could not be reached or needs updating.
        </p>
      )}

      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-zinc-600 mb-5">
        {(Object.keys(REASONING_LABELS) as ReasoningReported[]).map((r) => (
          <span key={r} className="flex items-center gap-1.5">
            <svg width={10} height={10}>
              <circle cx={5} cy={5} r={3} fill={REASONING_BAR_COLORS[r]} />
            </svg>
            {REASONING_LABELS[r]}
          </span>
        ))}
        <span className="flex items-center gap-1.5">
          <svg width={18} height={10}>
            <line x1={0} x2={18} y1={5} y2={5} stroke="#18181b" strokeWidth={1.75} />
          </svg>
          fitted line
        </span>
      </div>

      {data === null && <div className="text-sm text-zinc-500">Loading…</div>}
      {data !== null && data.series.length === 0 && (
        <div className="text-sm text-zinc-500">No matching requests in this time range.</div>
      )}

      {all && plotted(all) && (
        <div className="mb-6">
          <SpeedPanel series={all} scale={scale} wide />
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        {panels.map((series) => (
          <SpeedPanel key={seriesKey(series)} series={series} scale={scale} />
        ))}
      </div>

      {all && data?.min_requests != null && <OmittedNote groups={[[all], ...groups]} minRequests={data.min_requests} />}
    </div>
  );
}
