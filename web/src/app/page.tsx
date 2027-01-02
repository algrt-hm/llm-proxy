"use client";

import { useEffect, useState } from "react";
import Link from "next/link";
import {
  fetchStats,
  fetchCacheHitStats,
  fetchFailures,
  fetchRecentTraces,
} from "@/lib/api";
import type {
  ApiFailuresResponse,
  ModelGroupBy,
  RecentTracesResponse,
  StatsResponse,
  CacheHitStatsResponse,
} from "@/lib/types";
import {
  formatCost,
  formatLatency,
  formatTokens,
  successRate,
} from "@/lib/utils";
import TimeRangeSelect from "@/components/TimeRangeSelect";
import StatsTable from "@/components/StatsTable";
import BarChart from "@/components/BarChart";
import ModelGroupByToggle from "@/components/ModelGroupByToggle";
import ProviderBadge from "@/components/ProviderBadge";
import FailuresTable from "@/components/FailuresTable";
import { type TimeRangeValue, timeRangeToSince } from "@/lib/constants";

const NONE = <span className="text-zinc-400">—</span>;

const AUTO_REFRESH_MS = 60_000;

const RECENT_WINDOWS = [
  ["m1", "Traces, last 1 min"],
  ["m5", "Traces, last 5 mins"],
  ["m15", "Traces, last 15 mins"],
  ["m60", "Traces, last 1 hour"],
] as const;

type TokenField = "tok_in" | "tok_out" | "tok_total";

export default function DashboardPage() {
  const [timeRange, setTimeRange] = useState<TimeRangeValue>("24h");
  const [statsGroupBy, setStatsGroupBy] = useState<ModelGroupBy>("model_out");
  const [statsOkOnly, setStatsOkOnly] = useState(true);
  const [statsByEffort, setStatsByEffort] = useState(false);
  const [cacheGroupBy, setCacheGroupBy] = useState<ModelGroupBy>("model_out");
  const [hideZeroCacheHits, setHideZeroCacheHits] = useState(true);
  const [stats, setStats] = useState<StatsResponse | null>(null);
  const [cacheStats, setCacheStats] = useState<CacheHitStatsResponse | null>(
    null
  );
  const [failures, setFailures] = useState<ApiFailuresResponse | null>(null);
  const [recent, setRecent] = useState<RecentTracesResponse | null>(null);

  // Bumped by the Refresh button and the auto-refresh; every fetch below depends on it.
  const [refreshKey, setRefreshKey] = useState(0);
  // Fetches in flight, aborted ones included until they settle.
  const [pending, setPending] = useState(0);
  const refreshing = pending > 0;

  // Auto-refresh a minute after the last load finished, so a slow load is never
  // cut short. If the tab is hidden by then, wait until it is shown again.
  useEffect(() => {
    if (refreshing) return;
    const refresh = () => {
      if (!document.hidden) setRefreshKey((k) => k + 1);
    };
    const timer = setTimeout(() => {
      document.addEventListener("visibilitychange", refresh);
      refresh();
    }, AUTO_REFRESH_MS);
    return () => {
      clearTimeout(timer);
      document.removeEventListener("visibilitychange", refresh);
    };
  }, [refreshing]);

  useEffect(() => {
    const controller = new AbortController();
    setPending((n) => n + 1);
    fetchRecentTraces(controller.signal)
      .then(setRecent)
      .catch((err) => {
        if (err.name !== "AbortError") console.error(err);
      })
      .finally(() => setPending((n) => n - 1));
    return () => controller.abort();
  }, [refreshKey]);

  useEffect(() => {
    const controller = new AbortController();
    const since = timeRangeToSince(timeRange);
    setPending((n) => n + 1);
    fetchStats(
      {
        since,
        group_by: statsGroupBy,
        ok_only: statsOkOnly ? "1" : undefined,
        by_effort: statsByEffort ? "1" : undefined,
      },
      controller.signal
    )
      .then(setStats)
      .catch((err) => {
        if (err.name !== "AbortError") console.error(err);
      })
      .finally(() => setPending((n) => n - 1));
    return () => controller.abort();
  }, [timeRange, statsGroupBy, statsOkOnly, statsByEffort, refreshKey]);

  useEffect(() => {
    const controller = new AbortController();
    const since = timeRangeToSince(timeRange);
    setPending((n) => n + 1);
    fetchCacheHitStats({ since, group_by: cacheGroupBy }, controller.signal)
      .then(setCacheStats)
      .catch((err) => {
        if (err.name !== "AbortError") console.error(err);
      })
      .finally(() => setPending((n) => n - 1));
    return () => controller.abort();
  }, [timeRange, cacheGroupBy, refreshKey]);

  useEffect(() => {
    const controller = new AbortController();
    const since = timeRangeToSince(timeRange);
    setPending((n) => n + 1);
    fetchFailures({ since }, controller.signal)
      .then(setFailures)
      .catch((err) => {
        if (err.name !== "AbortError") console.error(err);
      })
      .finally(() => setPending((n) => n - 1));
    return () => controller.abort();
  }, [timeRange, refreshKey]);

  const totals = stats?.totals;
  const byProvider = stats?.by_provider ?? [];

  const tracesByProvider = byProvider
    .map((p) => ({ label: p.provider, value: p.traces, provider: p.provider }))
    .sort((a, b) => b.value - a.value);

  // The three token charts share one provider order (by total tokens), so a
  // provider sits in the same place in each; providers with no tokens at all
  // are left out.
  const tokenProviders = byProvider
    .filter((p) => p.tok_total > 0)
    .sort((a, b) => b.tok_total - a.tok_total);
  const tokensByProvider = (field: TokenField) =>
    tokenProviders.map((p) => ({
      label: p.provider,
      value: p[field],
      provider: p.provider,
    }));

  const latencyByProvider = byProvider
    .map((p) => ({ label: p.provider, value: p.avg_ms, provider: p.provider }))
    .sort((a, b) => b.value - a.value);

  // Unpriced models (cost null) add nothing; providers with no cost are left out.
  const costByProvider = stats
    ? Object.entries(
        stats.by_provider_model.reduce(
          (acc, s) => {
            if (s.cost !== null) acc[s.provider] = (acc[s.provider] || 0) + s.cost;
            return acc;
          },
          {} as Record<string, number>
        )
      )
        .filter(([, value]) => value > 0)
        .map(([label, value]) => ({ label, value, provider: label }))
        .sort((a, b) => b.value - a.value)
    : [];

  const totalCacheHits = cacheStats
    ? cacheStats.items.reduce((sum, i) => sum + i.cache_hits, 0)
    : 0;
  const totalCacheTraces = cacheStats
    ? cacheStats.items.reduce((sum, i) => sum + i.traces + i.cache_hits, 0)
    : 0;

  const showStatsModelIn = (stats?.group_by ?? statsGroupBy) === "model_in";
  const showCacheModelIn = (cacheStats?.group_by ?? cacheGroupBy) === "model_in";
  const visibleCacheItems = (cacheStats?.items ?? []).filter(
    (c) => !hideZeroCacheHits || c.cache_hits > 0
  );
  const failureItems = failures?.items ?? [];

  return (
    <div>
      <div className="flex items-center justify-between mb-6">
        <h1 className="text-xl font-semibold">Dashboard</h1>
        <div className="flex items-center gap-3">
          <TimeRangeSelect value={timeRange} onChange={setTimeRange} />
          <button
            type="button"
            onClick={() => setRefreshKey((k) => k + 1)}
            disabled={refreshing}
            className="px-3 py-1 text-xs border rounded hover:bg-zinc-100 disabled:opacity-40"
          >
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
        </div>
      </div>

      {/* Recent activity: fixed windows, independent of the time range */}
      <div className="grid grid-cols-4 gap-4 mb-4">
        {RECENT_WINDOWS.map(([field, title]) => (
          <div key={field} className="border rounded-lg p-4">
            <div className="text-xs text-zinc-500 mb-1">{title}</div>
            <div className="text-2xl font-semibold">
              {recent ? recent[field].toLocaleString() : "—"}
            </div>
          </div>
        ))}
      </div>

      {/* Summary cards */}
      <div className="grid grid-cols-4 gap-4 mb-8">
        <div className="border rounded-lg p-4">
          <div className="text-xs text-zinc-500 mb-1">Total Traces</div>
          <div className="text-2xl font-semibold">
            {totals ? totals.traces.toLocaleString() : "—"}
          </div>
        </div>
        <div className="border rounded-lg p-4">
          <div className="text-xs text-zinc-500 mb-1">Avg Latency</div>
          <div className="text-2xl font-semibold">
            {totals ? formatLatency(totals.avg_ms) : "—"}
          </div>
        </div>
        <div className="border rounded-lg p-4">
          <div className="text-xs text-zinc-500 mb-1">Success Rate</div>
          <div className="text-2xl font-semibold">
            {totals ? successRate(totals.ok, totals.traces) : "—"}
          </div>
        </div>
        <div className="border rounded-lg p-4">
          <div className="text-xs text-zinc-500 mb-1">Cache Hit Rate</div>
          <div className="text-2xl font-semibold">
            {totalCacheTraces > 0
              ? `${((totalCacheHits / totalCacheTraces) * 100).toFixed(1)}%`
              : "—"}
          </div>
        </div>
      </div>

      {/* Charts */}
      <div className="grid grid-cols-2 gap-6 mb-8">
        <div className="border rounded-lg p-4">
          <h3 className="text-sm font-medium text-zinc-500 mb-3">
            Traces by Provider
          </h3>
          <BarChart data={tracesByProvider} />
        </div>
        <div className="border rounded-lg p-4">
          <h3 className="text-sm font-medium text-zinc-500 mb-3">
            Avg Latency by Provider (s)
          </h3>
          <BarChart data={latencyByProvider} formatValue={(ms) => (ms / 1000).toFixed(1) + "s"} />
        </div>
      </div>

      {/* Token charts */}
      <div className="grid grid-cols-2 gap-6 mb-8">
        {(
          [
            ["tok_in", "Tokens In by Provider"],
            ["tok_out", "Tokens Out by Provider"],
            ["tok_total", "Total Tokens by Provider"],
          ] as const
        ).map(([field, title]) => (
          <div key={field} className="border rounded-lg p-4">
            <h3 className="text-sm font-medium text-zinc-500 mb-3">{title}</h3>
            <BarChart data={tokensByProvider(field)} formatValue={formatTokens} />
          </div>
        ))}
        <div className="border rounded-lg p-4">
          <h3 className="text-sm font-medium text-zinc-500 mb-3">
            Est. Cost by Provider ($)
          </h3>
          <BarChart data={costByProvider} formatValue={formatCost} />
        </div>
      </div>

      {/* Stats table */}
      <div className="border rounded-lg p-4 mb-8">
        <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
          <h3 className="text-sm font-medium text-zinc-500">
            By Provider / Model
          </h3>
          <div className="flex flex-wrap items-center gap-4">
            <label className="flex items-center gap-1.5 text-xs text-zinc-600 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={statsOkOnly}
                onChange={(e) => setStatsOkOnly(e.target.checked)}
                className="rounded accent-zinc-900"
              />
              Successful only
            </label>
            <label className="flex items-center gap-1.5 text-xs text-zinc-600 cursor-pointer select-none">
              <input
                type="checkbox"
                checked={statsByEffort}
                onChange={(e) => setStatsByEffort(e.target.checked)}
                className="rounded accent-zinc-900"
              />
              Split by effort
            </label>
            <ModelGroupByToggle
              name="stats-group-by"
              value={statsGroupBy}
              onChange={setStatsGroupBy}
            />
          </div>
        </div>
        <StatsTable
          stats={stats?.by_provider_model || []}
          showModelIn={showStatsModelIn}
          showEffort={stats?.by_effort ?? statsByEffort}
          showSuccess={!(stats?.ok_only ?? statsOkOnly)}
        />
      </div>

      {/* Token summary */}
      {totals && (
        <div className="border rounded-lg p-4 mb-8">
          <h3 className="text-sm font-medium text-zinc-500 mb-3">
            Token Usage
          </h3>
          <div className="grid grid-cols-4 gap-4 text-sm">
            <div>
              <span className="text-zinc-500">Input: </span>
              <span className="font-medium">
                {formatTokens(totals.tok_in)}
              </span>
            </div>
            <div>
              <span className="text-zinc-500">Output: </span>
              <span className="font-medium">
                {formatTokens(totals.tok_out)}
              </span>
            </div>
            <div>
              <span className="text-zinc-500">Thinking: </span>
              <span className="font-medium">
                {formatTokens(totals.tok_think)}
              </span>
            </div>
            <div>
              <span className="text-zinc-500">Total: </span>
              <span className="font-medium">
                {formatTokens(totals.tok_total)}
              </span>
            </div>
          </div>
        </div>
      )}

      {/* Cache hit rates */}
      {cacheStats && cacheStats.items.length > 0 && (
        <div className="border rounded-lg p-4 mb-8">
          <div className="flex flex-wrap items-center justify-between gap-3 mb-3">
            <h3 className="text-sm font-medium text-zinc-500">
              Cache Hit Rates
            </h3>
            <div className="flex flex-wrap items-center gap-4">
              <label className="flex items-center gap-1.5 text-xs text-zinc-600 cursor-pointer select-none">
                <input
                  type="checkbox"
                  checked={hideZeroCacheHits}
                  onChange={(e) => setHideZeroCacheHits(e.target.checked)}
                  className="rounded accent-zinc-900"
                />
                Hide 0 hits
              </label>
              <ModelGroupByToggle
                name="cache-group-by"
                value={cacheGroupBy}
                onChange={setCacheGroupBy}
              />
            </div>
          </div>
          {visibleCacheItems.length === 0 ? (
            <p className="text-zinc-400 text-sm py-8 text-center">
              No rows with cache hits
            </p>
          ) : (
            <div className="overflow-x-auto">
              <table className="w-full text-sm">
                <thead>
                  <tr className="border-b text-left text-zinc-500">
                    <th className="py-2 pr-3 font-medium">Provider</th>
                    <th className="py-2 pr-3 font-medium">Model (out)</th>
                    {showCacheModelIn && (
                      <th className="py-2 pr-3 font-medium">Model (in)</th>
                    )}
                    <th className="py-2 pr-3 font-medium text-right">Traces</th>
                    <th className="py-2 pr-3 font-medium text-right">
                      Cache Hits
                    </th>
                    <th className="py-2 pr-3 font-medium text-right">Hit %</th>
                  </tr>
                </thead>
                <tbody>
                  {visibleCacheItems.map((c) => (
                    <tr
                      key={`${c.provider}-${c.model ?? ""}-${c.model_out ?? ""}`}
                      className="border-b border-zinc-100"
                    >
                      <td className="py-2 pr-3">
                        <ProviderBadge provider={c.provider} />
                      </td>
                      <td className="py-2 pr-3 font-mono text-xs">
                        {c.model_out ?? NONE}
                      </td>
                      {showCacheModelIn && (
                        <td className="py-2 pr-3 font-mono text-xs">
                          {c.model ?? NONE}
                        </td>
                      )}
                      <td className="py-2 pr-3 text-right">{c.traces}</td>
                      <td className="py-2 pr-3 text-right">{c.cache_hits}</td>
                      <td className="py-2 pr-3 text-right">{c.hit_pct}%</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </div>
      )}

      {/* API failures */}
      <div className="border rounded-lg p-4">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-medium text-zinc-500">API Failures</h3>
          {failureItems.length > 0 && (
            <Link
              href={`/traces?status=error&range=${timeRange}`}
              className="text-xs text-blue-600 hover:underline"
            >
              View all in Traces &rarr;
            </Link>
          )}
        </div>
        <FailuresTable failures={failureItems} />
      </div>
    </div>
  );
}
