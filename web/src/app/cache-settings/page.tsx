"use client";

import { useEffect, useState } from "react";
import { fetchCacheSettings } from "@/lib/api";
import type { CacheSettings, CacheSettingsResponse, CacheUsage, RestCacheSetting } from "@/lib/types";
import { formatDate, formatNumber, successRate } from "@/lib/utils";
import { PROVIDER_COLORS, type TimeRangeValue, timeRangeToSince } from "@/lib/constants";
import TimeRangeSelect from "@/components/TimeRangeSelect";
import ProviderBadge from "@/components/ProviderBadge";

const BRAVE = "brave";

/** PROVIDER_COLORS is the viewer's list of LLM providers (as in the latency and stats routes). */
function isLlmProvider(provider: string): boolean {
  return Object.hasOwn(PROVIDER_COLORS, provider);
}

const UNITS: [string, number][] = [
  ["year", 31_536_000],
  ["day", 86_400],
  ["hour", 3_600],
  ["min", 60],
  ["s", 1],
];

/** 600 → "10 min", 86400 → "1 day". */
function formatSeconds(seconds: number): string {
  for (const [unit, size] of UNITS) {
    if (seconds >= size && seconds % size === 0) {
      const n = seconds / size;
      const plural = n !== 1 && (unit === "year" || unit === "day" || unit === "hour");
      return `${n} ${unit}${plural ? "s" : ""}`;
    }
  }
  return `${seconds} s`;
}

function Pill({ on, children }: { on: boolean; children: React.ReactNode }) {
  const colors = on ? "bg-green-100 text-green-800" : "bg-zinc-100 text-zinc-600";
  return <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${colors}`}>{children}</span>;
}

/** A cache time: null = no expiry, 0 = off, undefined = not known (no snapshot). */
function CacheTime({ seconds }: { seconds: number | null | undefined }) {
  if (seconds === undefined) return <span className="text-xs text-zinc-400">Unknown</span>;
  if (seconds === null) return <Pill on>No expiry</Pill>;
  if (seconds <= 0) return <Pill on={false}>Off</Pill>;
  return <Pill on>{formatSeconds(seconds)}</Pill>;
}

function UsageCells({ usage }: { usage: CacheUsage | undefined }) {
  const calls = usage?.calls ?? 0;
  const hits = usage?.hits ?? 0;
  return (
    <>
      <td className="py-1.5 pr-4 text-right tabular-nums">{formatNumber(calls)}</td>
      <td className="py-1.5 pr-4 text-right tabular-nums">{formatNumber(hits)}</td>
      <td className="py-1.5 pr-4 text-right tabular-nums">{successRate(hits, calls + hits)}</td>
    </>
  );
}

function Rules({ rules }: { rules: string[] }) {
  return (
    <ul className="mt-3 list-disc ml-5 text-xs text-zinc-500 space-y-0.5">
      {rules.map((rule) => (
        <li key={rule}>{rule}</li>
      ))}
    </ul>
  );
}

/** Headers an upstream forwards beyond the defaults, marked when they are not part of the cache key. */
function ExtraHeaders({ setting, settings }: { setting: RestCacheSetting; settings: CacheSettings }) {
  const defaults = new Set(settings.rest_default_forwarded_headers ?? []);
  const unkeyed = new Set(settings.rest_unkeyed_headers ?? []);
  const extras = (setting.forwarded_headers ?? []).filter((h) => !defaults.has(h));
  if (extras.length === 0) return <span className="text-zinc-400">—</span>;
  return (
    <span className="flex flex-wrap gap-1">
      {extras.map((h) => (
        <span key={h} className="font-mono text-xs bg-zinc-100 rounded px-1" title={unkeyed.has(h) ? "Forwarded, but not part of the cache key" : "Forwarded, and part of the cache key"}>
          {h}
          {unkeyed.has(h) && <span className="text-zinc-400"> (not in key)</span>}
        </span>
      ))}
    </span>
  );
}

const TH = "py-1.5 pr-4 font-medium text-zinc-500 whitespace-nowrap";

function UsageHeaders() {
  return (
    <>
      <th className={`${TH} text-right`}>Upstream calls</th>
      <th className={`${TH} text-right`}>From cache</th>
      <th className={`${TH} text-right`}>Hit rate</th>
    </>
  );
}

function Loading() {
  return <p className="text-sm text-zinc-400">Loading…</p>;
}

interface RestRow {
  name: string;
  setting?: RestCacheSetting;
}

export default function CacheSettingsPage() {
  const [timeRange, setTimeRange] = useState<TimeRangeValue>("7d");
  const [data, setData] = useState<CacheSettingsResponse | null>(null);
  const [loading, setLoading] = useState(true);
  const [failed, setFailed] = useState(false);

  useEffect(() => {
    // Abort the previous range's request, so a slow answer can't overwrite a newer one.
    const controller = new AbortController();
    setLoading(true);
    fetchCacheSettings({ since: timeRangeToSince(timeRange) }, controller.signal)
      .then((result) => {
        if (controller.signal.aborted) return;
        setFailed(result === null);
        if (result) setData(result);
      })
      .catch(() => {
        if (!controller.signal.aborted) setFailed(true);
      })
      .finally(() => {
        if (!controller.signal.aborted) setLoading(false);
      });
    return () => controller.abort();
  }, [timeRange]);

  const settings = data?.settings ?? null;
  const usage = data?.usage ?? [];
  const usageBy = new Map(usage.map((u) => [u.provider, u]));
  const configured = new Set((settings?.rest ?? []).map((r) => r.name));
  // Configured upstreams first, then any other non-LLM provider with traffic in
  // the period: an upstream since removed, or every upstream before the proxy
  // has saved a snapshot.
  const restRows: RestRow[] = [
    ...(settings?.rest ?? []).map((setting) => ({ name: setting.name, setting })),
    ...usage
      .filter((u) => u.provider !== BRAVE && !isLlmProvider(u.provider) && !configured.has(u.provider))
      .map((u) => ({ name: u.provider })),
  ];
  const llmUsage = usage.filter((u) => isLlmProvider(u.provider));

  return (
    <div className="max-w-6xl">
      <div className="flex items-center justify-between mb-1">
        <h1 className="text-xl font-semibold">Cache Settings</h1>
        <TimeRangeSelect value={timeRange} onChange={setTimeRange} />
      </div>
      <p className="text-sm text-zinc-500 mb-6">
        What the proxy caches and for how long, as it reported at its last start
        {settings ? ` (${formatDate(settings.updated_at)})` : ""}. The counts cover the selected period: requests that
        went upstream, and requests answered from the cache instead.
      </p>

      {failed && (
        <div className="mb-4 border border-red-200 bg-red-50 text-red-800 rounded-lg p-3 text-sm">
          Could not load the cache settings{data ? "; showing the last ones loaded" : ""}.
        </div>
      )}
      {data && !settings && (
        <div className="mb-4 border border-amber-200 bg-amber-50 text-amber-800 rounded-lg p-3 text-sm">
          The proxy hasn&apos;t saved its cache settings yet. Restart it with the current version; the counts below are
          still from the traces.
        </div>
      )}

      <div className={loading && data ? "opacity-60 transition-opacity" : undefined}>
        <section className="border rounded-lg p-4 mb-6">
          <h2 className="text-sm font-medium text-zinc-500 mb-3">REST pass-through</h2>
          {data === null ? (
            loading ? <Loading /> : null
          ) : restRows.length === 0 ? (
            <p className="text-sm text-zinc-400">No REST upstreams are configured.</p>
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left border-b">
                  <th className={TH}>Upstream</th>
                  <th className={TH}>Cache time</th>
                  <UsageHeaders />
                  <th className={TH}>Extra headers</th>
                  <th className={TH}>Base URL</th>
                </tr>
              </thead>
              <tbody>
                {restRows.map(({ name, setting }) => (
                  <tr key={name} className="border-b border-zinc-100 last:border-0">
                    <td className="py-1.5 pr-4">
                      <ProviderBadge provider={name} />
                    </td>
                    <td className="py-1.5 pr-4">
                      {!settings ? (
                        <CacheTime seconds={undefined} />
                      ) : !setting ? (
                        <span className="text-xs text-zinc-400 whitespace-nowrap" title="Had traffic in this period but isn't in LLM_PROXY_REST_UPSTREAMS">
                          Not configured
                        </span>
                      ) : setting.configured ? (
                        <CacheTime seconds={setting.cache_ttl_s ?? 0} />
                      ) : (
                        <span className="text-red-700 text-xs">{setting.detail}</span>
                      )}
                    </td>
                    <UsageCells usage={usageBy.get(name)} />
                    <td className="py-1.5 pr-4">
                      {settings && setting?.configured ? <ExtraHeaders setting={setting} settings={settings} /> : <span className="text-zinc-400">—</span>}
                    </td>
                    <td className="py-1.5 pr-4 text-xs text-zinc-500 font-mono break-all">{setting?.base_url ?? "—"}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          )}
          {settings && <Rules rules={settings.rest_rules} />}
        </section>

        <section className="border rounded-lg p-4 mb-6">
          <h2 className="text-sm font-medium text-zinc-500 mb-3">Brave Search</h2>
          {data === null ? (
            loading ? <Loading /> : null
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left border-b">
                  <th className={TH}>Upstream</th>
                  <th className={TH}>Cache time</th>
                  <UsageHeaders />
                  <th className={TH}></th>
                </tr>
              </thead>
              <tbody>
                <tr>
                  <td className="py-1.5 pr-4">
                    <ProviderBadge provider={BRAVE} />
                  </td>
                  <td className="py-1.5 pr-4">
                    {!settings ? <CacheTime seconds={undefined} /> : settings.brave.cached ? <Pill on>On</Pill> : <CacheTime seconds={0} />}
                  </td>
                  <UsageCells usage={usageBy.get(BRAVE)} />
                  <td className="py-1.5 pr-4 text-xs text-zinc-500">{settings?.brave.reason}</td>
                </tr>
              </tbody>
            </table>
          )}
        </section>

        <section className="border rounded-lg p-4">
          <h2 className="text-sm font-medium text-zinc-500 mb-1">LLM responses</h2>
          {settings && (
            <div className="text-sm mb-3 space-y-0.5">
              <div>
                <span className="text-zinc-500">Cache time:</span> <CacheTime seconds={settings.llm.ttl_s} />
              </div>
              <div>
                <span className="text-zinc-500">Applies to:</span> {settings.llm.applies_to}
              </div>
              <div>
                <span className="text-zinc-500">Keyed on:</span> {settings.llm.key}
              </div>
              <div>
                <span className="text-zinc-500">To skip it:</span> <span className="font-mono text-xs">{settings.llm.opt_out}</span>
              </div>
            </div>
          )}
          {data === null ? (
            loading ? <Loading /> : null
          ) : (
            <table className="w-full text-sm">
              <thead>
                <tr className="text-left border-b">
                  <th className={TH}>Provider</th>
                  <UsageHeaders />
                </tr>
              </thead>
              <tbody>
                {llmUsage.length === 0 ? (
                  <tr>
                    <td colSpan={4} className="py-2 text-zinc-400">
                      No LLM requests in this period.
                    </td>
                  </tr>
                ) : (
                  llmUsage.map((u) => (
                    <tr key={u.provider} className="border-b border-zinc-100 last:border-0">
                      <td className="py-1.5 pr-4">
                        <ProviderBadge provider={u.provider} />
                      </td>
                      <UsageCells usage={u} />
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          )}
          {settings && <Rules rules={settings.llm.rules} />}
        </section>
      </div>
    </div>
  );
}
