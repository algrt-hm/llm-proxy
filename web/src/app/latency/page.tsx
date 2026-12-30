"use client";

import { useEffect, useMemo, useState } from "react";
import { fetchLatency } from "@/lib/api";
import type { LatencyGroupBy, LatencyResponse, ReasoningReported } from "@/lib/types";
import LatencyScatter, {
  MIN_POINTS_FOR_PERCENTILES,
  type LatencyScale,
} from "@/components/LatencyScatter";
import MeanLatencyBars from "@/components/MeanLatencyBars";
import ProviderBadge from "@/components/ProviderBadge";
import TimeRangeSelect from "@/components/TimeRangeSelect";
import {
  effortLabel,
  EFFORTS,
  type EffortValue,
  LATENCY_DOT_COLOR,
  LATENCY_ERROR_COLOR,
  PERCENTILE_LINE_COLORS,
  REASONING_LABELS,
  type TimeRangeValue,
  timeRangeToSince,
} from "@/lib/constants";

const SCALES: { label: string; value: LatencyScale }[] = [
  { label: "Log", value: "log" },
  { label: "Linear", value: "linear" },
];

const GROUPINGS: { label: string; value: LatencyGroupBy }[] = [
  { label: "Model (out)", value: "model_out" },
  { label: "Provider", value: "provider" },
];

// Mean and standard deviation, as a whole number in either unit.
function formatStat(ms: number): string {
  return ms < 999.5 ? `${Math.round(ms)}ms` : `${Math.round(ms / 1000)}s`;
}

export default function LatencyPage() {
  const [timeRange, setTimeRange] = useState<TimeRangeValue>("7d");
  const [scale, setScale] = useState<LatencyScale>("log");
  const [groupBy, setGroupBy] = useState<LatencyGroupBy>("model_out");
  // On by default: a model at two efforts is in effect two models.
  const [splitByEffort, setSplitByEffort] = useState(true);
  const [effort, setEffort] = useState<EffortValue | "">("");
  const [reasoning, setReasoning] = useState<ReasoningReported | "">("");
  const [okOnly, setOkOnly] = useState(true);
  const [data, setData] = useState<LatencyResponse | null>(null);
  // The window the loaded data covers, so every panel shares one time axis.
  const [window, setWindow] = useState<{ since?: number; until: number } | null>(null);

  // A provider's panel already pools its models, so it isn't split.
  const byEffort = splitByEffort && groupBy === "model_out";
  // Always split: effort alone doesn't say whether a request was reasoned about.
  const byReasoning = groupBy === "model_out";

  useEffect(() => {
    const controller = new AbortController();
    const since = timeRangeToSince(timeRange);
    setData(null);
    fetchLatency(
      {
        since,
        ok_only: okOnly ? "1" : undefined,
        group_by: groupBy,
        by_effort: byEffort ? "1" : undefined,
        effort: effort || undefined,
        by_reasoning: byReasoning ? "1" : undefined,
        reasoning: reasoning || undefined,
      },
      controller.signal
    )
      .then((response) => {
        setData(response);
        setWindow({ since: since ? Date.parse(since) : undefined, until: Date.now() });
      })
      .catch((err) => {
        if (err.name !== "AbortError") console.error(err);
      });
    return () => controller.abort();
  }, [timeRange, okOnly, groupBy, byEffort, effort, byReasoning, reasoning]);

  const xDomain = useMemo<[number, number]>(() => {
    const until = window?.until ?? Date.now();
    if (window?.since) return [window.since, until];
    // "All": start at the earliest request loaded.
    const first = Math.min(...(data?.series ?? []).map((s) => s.points[0]?.[1] ?? until), until);
    return [first, until];
  }, [data, window]);

  const filterText = [
    effort && ` with effort “${effortLabel(effort)}”`,
    reasoning && ` marked “${REASONING_LABELS[reasoning]}”`,
  ]
    .filter(Boolean)
    .join("");

  return (
    <div>
      <div className="flex items-center justify-between gap-x-4 mb-2">
        <h1 className="text-xl font-semibold">Latency</h1>
        <div className="flex flex-wrap items-center justify-end gap-x-4 gap-y-2">
          <fieldset className="flex items-center gap-3 text-xs text-zinc-600">
            <legend className="sr-only">Group charts by</legend>
            <span className="text-zinc-400">Group by:</span>
            {GROUPINGS.map((option) => (
              <label key={option.value} className="flex items-center gap-1 cursor-pointer">
                <input
                  type="radio"
                  name="latency-group-by"
                  value={option.value}
                  checked={groupBy === option.value}
                  onChange={() => setGroupBy(option.value)}
                  className="accent-zinc-900"
                />
                {option.label}
              </label>
            ))}
          </fieldset>
          {groupBy === "model_out" && (
            <label className="flex items-center gap-1.5 text-xs text-zinc-600 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={splitByEffort}
                onChange={(e) => setSplitByEffort(e.target.checked)}
                className="rounded accent-zinc-900"
              />
              Split by effort
            </label>
          )}
          <label
            className="flex items-center gap-1.5 text-xs text-zinc-600"
            title="Effort level as requested or, when none was sent, the model's own default. no level: reasoning was off, or the model has no levels (Reasoning (out) says which). default: none was sent and the model's default isn't known"
          >
            <span className="text-zinc-400">Effort (in):</span>
            <select
              value={effort}
              onChange={(e) => setEffort(e.target.value as EffortValue | "")}
              className="border rounded px-2 py-1 text-xs bg-white"
            >
              <option value="">All</option>
              {EFFORTS.map((value) => (
                <option key={value} value={value}>
                  {effortLabel(value)}
                </option>
              ))}
            </select>
          </label>
          <label
            className="flex items-center gap-1.5 text-xs text-zinc-600"
            title="Whether the response reports any reasoning, whatever effort was requested. not reported: the provider didn't say"
          >
            <span className="text-zinc-400">Reasoning (out):</span>
            <select
              value={reasoning}
              onChange={(e) => setReasoning(e.target.value as ReasoningReported | "")}
              className="border rounded px-2 py-1 text-xs bg-white"
            >
              <option value="">All</option>
              {Object.entries(REASONING_LABELS).map(([value, label]) => (
                <option key={value} value={value}>
                  {label}
                </option>
              ))}
            </select>
          </label>
          <label className="flex items-center gap-1.5 text-xs text-zinc-600 cursor-pointer select-none">
            <input
              type="checkbox"
              checked={okOnly}
              onChange={(e) => setOkOnly(e.target.checked)}
              className="rounded accent-zinc-900"
            />
            Successful only
          </label>
          <div className="flex gap-1">
            {SCALES.map((option) => (
              <button
                key={option.value}
                onClick={() => setScale(option.value)}
                className={`px-3 py-1 text-xs rounded ${
                  scale === option.value
                    ? "bg-zinc-900 text-white"
                    : "bg-zinc-100 text-zinc-600 hover:bg-zinc-200"
                }`}
              >
                {option.label}
              </button>
            ))}
          </div>
          <TimeRangeSelect value={timeRange} onChange={setTimeRange} />
        </div>
      </div>

      {data?.by_effort && <MeanLatencyBars series={data.series} scale={scale} />}

      <p className="text-sm text-zinc-500 mb-3">
        One dot per request, by{" "}
        {groupBy === "provider" ? "provider" : "provider and response model (or API endpoint)"}
        {(byEffort || byReasoning) &&
          `, split by ${[byEffort && "requested effort", byReasoning && "whether the response reports reasoning"].filter(Boolean).join(" and ")}`}. Percentiles cover
        every {okOnly ? "successful request" : "request"} in the window
        {filterText}
        {filterText && " (embeddings and non-LLM APIs are hidden)"}
        {okOnly ? "" : ", errors included"}, and are drawn once a panel has {MIN_POINTS_FOR_PERCENTILES}{" "}
        requests. Click a dot to open its trace.
      </p>

      {/* Legend: the same encoding in every panel */}
      <div className="flex flex-wrap items-center gap-x-5 gap-y-1 text-xs text-zinc-600 mb-5">
        <span className="flex items-center gap-1.5">
          <svg width={10} height={10}>
            <circle cx={5} cy={5} r={3} fill={LATENCY_DOT_COLOR} />
          </svg>
          request
        </span>
        {!okOnly && (
          <span className="flex items-center gap-1.5">
            <svg width={10} height={10}>
              <path d="M2 2l6 6M2 8l6-6" stroke={LATENCY_ERROR_COLOR} strokeWidth={1.6} />
            </svg>
            error (HTTP 4xx/5xx or no response)
          </span>
        )}
        {(data?.percentiles ?? []).map((p, i) => (
          <span key={p} className="flex items-center gap-1.5">
            <svg width={18} height={10}>
              <line x1={0} x2={18} y1={5} y2={5} stroke={PERCENTILE_LINE_COLORS[i]} strokeWidth={2} />
            </svg>
            p{Math.round(p * 100)}
          </span>
        ))}
      </div>

      {data === null && <div className="text-sm text-zinc-500">Loading…</div>}
      {data !== null && data.series.length === 0 && (
        <div className="text-sm text-zinc-500">
          No requests{filterText} in this time range.
        </div>
      )}

      <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
        {(data?.series ?? []).map((series) => (
          <div key={`${series.provider}/${series.model ?? ""}/${series.effort ?? ""}/${series.reasoning ?? ""}`} className="border rounded-lg p-4 min-w-0">
            <div className="flex items-center justify-between gap-3 mb-2">
              <div className="flex items-center gap-2 min-w-0">
                <ProviderBadge provider={series.provider} />
                {(data?.group_by ?? groupBy) !== "provider" && (
                  <h3
                    className="text-sm font-medium text-zinc-700 truncate"
                    title={series.model ?? undefined}
                  >
                    {series.model ?? <span className="text-zinc-400">—</span>}
                  </h3>
                )}
                {series.effort && series.effort !== "none" && (
                  <span
                    className="shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-xs text-zinc-700"
                    title="Reasoning effort as requested, or the model's default"
                  >
                    {series.effort}
                  </span>
                )}
                {series.reasoning && (
                  <span
                    className="shrink-0 rounded bg-zinc-100 px-1.5 py-0.5 text-xs text-zinc-700"
                    title="Whether the responses report any reasoning"
                  >
                    {REASONING_LABELS[series.reasoning]}
                  </span>
                )}
                <span className="text-xs text-zinc-500 shrink-0">
                  μ {formatStat(series.mean)} · σ {formatStat(series.stddev)}
                </span>
              </div>
              <div className="text-xs text-zinc-500 shrink-0">
                {series.n.toLocaleString()} {series.n === 1 ? "request" : "requests"}
              </div>
            </div>
            <LatencyScatter series={series} percentiles={data!.percentiles} xDomain={xDomain} scale={scale} />
          </div>
        ))}
      </div>
    </div>
  );
}
