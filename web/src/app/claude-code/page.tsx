"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteClaudeCodeToken, fetchClaudeCode, saveClaudeCodeToken } from "@/lib/api";
import {
  WINDOW_LABELS,
  computeTokenIntensity,
  computeWindowPace,
  formatCompactTok,
  formatPaceBadge,
  formatPaceDetail,
  formatTokenIntensityLine,
  formatWindowPill,
  isProxyLimitRejected,
  mergeUsageWindows,
  timestampMs,
  windowTone,
  type MergedWindow,
  type PaceStatus,
} from "@/lib/claude-code";
import { explainUsage } from "@/lib/claude-code-explain";
import type { ClaudeCodeInfo, ClaudeCodePreviousWeek, ClaudeCodeStatus, ClaudeCodeStatusline, ClaudeCodeTokenBucket } from "@/lib/types";
import { formatAge, formatDate } from "@/lib/utils";
import StatusBadge from "@/components/StatusBadge";

const REFRESH_MS = 30_000;

type PillTone = "green" | "blue" | "amber" | "red" | "zinc";

function Pill({ tone, children }: { tone: PillTone; children: React.ReactNode }) {
  const colors: Record<PillTone, string> = {
    green: "bg-green-100 text-green-800",
    blue: "bg-sky-100 text-sky-800",
    amber: "bg-amber-100 text-amber-800",
    red: "bg-red-100 text-red-800",
    zinc: "bg-zinc-100 text-zinc-600",
  };
  return <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${colors[tone]}`}>{children}</span>;
}

function pacePillTone(status: PaceStatus): PillTone {
  switch (status) {
    case "under":
      return "blue";
    case "on_pace":
      return "green";
    case "over":
      return "amber";
    case "at_limit":
      return "red";
  }
}

function barFillClass(paceStatus: PaceStatus | null, fallbackTone: "green" | "amber" | "red" | "zinc"): string {
  if (paceStatus !== null) {
    switch (paceStatus) {
      case "under":
        return "bg-sky-500";
      case "on_pace":
        return "bg-emerald-500";
      case "over":
        return "bg-amber-500";
      case "at_limit":
        return "bg-red-500";
    }
  }
  switch (fallbackTone) {
    case "red":
      return "bg-red-500";
    case "amber":
      return "bg-amber-500";
    case "green":
      return "bg-emerald-500";
    default:
      return "bg-zinc-400";
  }
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-4 py-1.5 text-sm border-b border-zinc-100 last:border-0">
      <div className="w-44 shrink-0 text-zinc-500">{label}</div>
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

function sourceLabel(w: MergedWindow): string {
  if (w.source === "statusline") {
    return w.host ? `statusline · ${w.host}` : "statusline";
  }
  return "proxy";
}

function AuthSource({ source }: { source: string | null | undefined }) {
  if (!source) return <span className="text-zinc-400">—</span>;
  if (source === "none") return <span>Subscription token (no API key)</span>;
  return (
    <span className="text-amber-700">
      {source}: the CLI used an API key instead of the subscription token
    </span>
  );
}

function WindowCard({
  w,
  now,
  tokenBuckets,
  previousWeek,
}: {
  w: MergedWindow;
  now: number;
  tokenBuckets: ClaudeCodeTokenBucket[];
  previousWeek: ClaudeCodePreviousWeek | null;
}) {
  // The window has started again since this reading, so its figure is out of date.
  const reset = w.resets_at !== null && timestampMs(w.resets_at) <= now;
  const pace = reset ? null : computeWindowPace(w, now);
  const intensity =
    !reset && w.name === "seven_day"
      ? computeTokenIntensity(tokenBuckets, w, now, undefined, previousWeek)
      : null;
  const calibration = intensity?.calibratedFrom
    ? { tokens: intensity.calibratedFrom.tokens, period: "the previous week" }
    : { tokens: intensity?.tokensInWindow ?? 0, period: "this window" };
  const usageTone = windowTone(w.status, w.utilization);
  const showBar = !reset && w.utilization !== null;
  const fillPct = showBar ? Math.min(100, Math.max(0, w.utilization! * 100)) : 0;
  const elapsedPct = pace ? Math.min(100, Math.max(0, pace.elapsed * 100)) : null;

  return (
    <div className="py-3 first:pt-0 last:pb-0">
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="text-sm font-medium text-zinc-800">{WINDOW_LABELS[w.name] ?? w.name}</span>
          {reset ? (
            <Pill tone="zinc">reset</Pill>
          ) : (
            <Pill tone={usageTone}>{formatWindowPill(w.status, w.utilization)}</Pill>
          )}
          {pace && <Pill tone={pacePillTone(pace.status)}>{formatPaceBadge(pace)}</Pill>}
        </div>
        <span className="text-xs text-zinc-400 whitespace-nowrap" title={formatDate(w.seen_at)}>
          {sourceLabel(w)}, {formatAge(w.seen_at, now)}
        </span>
      </div>

      {showBar && (
        <div className="mt-2.5 mb-1.5 relative h-2.5 w-full rounded-full bg-zinc-100">
          <div
            className={`h-full rounded-full ${barFillClass(pace?.status ?? null, usageTone)}`}
            style={{ width: `${fillPct}%` }}
          />
          {elapsedPct !== null && (
            <div
              className="absolute -top-1 h-4.5 w-0.5 -translate-x-1/2 rounded-full bg-zinc-700"
              style={{ left: `${elapsedPct}%` }}
              title={`Pro-rata target: ${Math.round(elapsedPct)}% elapsed`}
            />
          )}
        </div>
      )}

      <div className="mt-1 flex flex-wrap items-baseline justify-between gap-x-4 gap-y-0.5 text-xs text-zinc-500">
        <div>
          {pace ? (
            <>
              <span>{formatPaceDetail(pace)}</span>
              <span className="text-zinc-400"> · pro rata {Math.round(pace.elapsed * 100)}%</span>
            </>
          ) : reset ? (
            <span className="text-zinc-400">Window rolled over since this reading</span>
          ) : null}
        </div>
        <div className="text-zinc-400 whitespace-nowrap">
          {w.resets_at === null
            ? "—"
            : reset
              ? `reset ${formatDate(w.resets_at)}`
              : `resets ${formatDate(w.resets_at)}`}
        </div>
      </div>

      {intensity && (
        <div
          className="mt-1.5 text-xs text-zinc-600"
          title={
            intensity.tokPerPct !== null
              ? `Claude Code hook fresh tokens (input + cache write + output) since local midnight. Calibrated from ${formatCompactTok(calibration.tokens)} tokens in ${calibration.period} (~${formatCompactTok(intensity.tokPerPct)} tok per 1%).`
              : "Claude Code hook fresh tokens (input + cache write + output) since local midnight."
          }
        >
          {formatTokenIntensityLine(intensity)}
        </div>
      )}
    </div>
  );
}

/** The card's figures in plain English; recomputed with them on every refresh. */
function UsageExplained({
  windows,
  tokenBuckets,
  previousWeek,
  now,
}: {
  windows: MergedWindow[];
  tokenBuckets: ClaudeCodeTokenBucket[];
  previousWeek: ClaudeCodePreviousWeek | null;
  now: number;
}) {
  const week = windows.find((w) => w.name === "seven_day" && timestampMs(w.resets_at) > now) ?? null;
  const explanation = explainUsage(
    windows,
    computeTokenIntensity(tokenBuckets, week, now, undefined, previousWeek),
    now
  );
  if (!explanation) return null;
  return (
    <div className="mt-3 pt-3 border-t border-zinc-100 text-sm text-zinc-600">
      <h3 className="text-sm font-medium text-zinc-500 mb-2">What this means</h3>
      {explanation.summary && <p className="text-zinc-800">{explanation.summary}</p>}
      {explanation.sections.map((section) => (
        <div key={section.title} className="mt-3">
          <h4 className="font-medium text-zinc-800 mb-1">{section.title}</h4>
          <ul className="list-disc pl-5 space-y-1">
            {section.items.map((item) => (
              <li key={item.term}>
                <span className="font-medium text-zinc-800">{item.term}:</span> {item.text}
              </li>
            ))}
          </ul>
        </div>
      ))}
    </div>
  );
}

function SubscriptionUsage({
  status,
  statusline,
  tokenBuckets,
  previousWeek,
}: {
  status: ClaudeCodeStatus | null;
  statusline: ClaudeCodeStatusline | null;
  tokenBuckets: ClaudeCodeTokenBucket[];
  previousWeek: ClaudeCodePreviousWeek | null;
}) {
  const now = Date.now();
  const windows = mergeUsageWindows(status, statusline);
  const limit = status?.rate_limit;
  const overallRejected = isProxyLimitRejected(status, now);
  const hasSevenDay = windows.some((w) => w.name === "seven_day" && !(w.resets_at !== null && timestampMs(w.resets_at) <= now));
  const fallbackIntensity = !hasSevenDay ? computeTokenIntensity(tokenBuckets, null, now) : null;

  return (
    <div>
      {overallRejected && limit && (
        <div className="mb-3 text-sm">
          <Pill tone="red">rejected</Pill>
          <span className="ml-2 text-xs text-zinc-400">
            proxy, {formatAge(limit.seen_at, now)} ({formatDate(limit.seen_at)})
          </span>
        </div>
      )}

      {windows.length > 0 ? (
        <div className="divide-y divide-zinc-100">
          {windows.map((w) => (
            <WindowCard key={w.name} w={w} now={now} tokenBuckets={tokenBuckets} previousWeek={previousWeek} />
          ))}
        </div>
      ) : limit && !overallRejected ? (
        <div className="py-1 text-sm">
          <Pill tone={windowTone(limit.status, limit.utilization)}>{limit.status}</Pill>
          <span className="ml-2 text-xs text-zinc-400">
            proxy, {formatAge(limit.seen_at, now)} ({formatDate(limit.seen_at)})
          </span>
        </div>
      ) : !overallRejected ? (
        <p className="text-sm text-zinc-400">No subscription usage readings yet.</p>
      ) : null}

      {fallbackIntensity && (
        <div className="mt-2 text-xs text-zinc-600">{formatTokenIntensityLine(fallbackIntensity)}</div>
      )}

      <div className="mt-3 pt-2.5 border-t border-zinc-100 text-xs text-zinc-400 space-y-1">
        {statusline ? (
          <div>
            Statusline hook: last reported {formatAge(statusline.seen_at, now)} ({formatDate(statusline.seen_at)})
            {statusline.host && <> from <span className="font-mono text-zinc-500">{statusline.host}</span></>}
            {statusline.claude_code_version && <> · CLI {statusline.claude_code_version}</>}
          </div>
        ) : (
          <div>
            No Claude Code statusline reports yet. Wire{" "}
            <code className="font-mono bg-zinc-100 text-zinc-600 px-1 rounded">scripts/claude_statusline.py</code> into{" "}
            <code className="font-mono bg-zinc-100 text-zinc-600 px-1 rounded">~/.claude/settings.json</code> to push
            live 5-hour and 7-day usage from interactive sessions.
          </div>
        )}
      </div>

      <UsageExplained windows={windows} tokenBuckets={tokenBuckets} previousWeek={previousWeek} now={now} />
    </div>
  );
}

function ProxyStatus({ status }: { status: ClaudeCodeStatus | null }) {
  if (!status?.last_request) {
    return <p className="text-sm text-zinc-400">No anthropic/ requests since the proxy started reporting.</p>;
  }
  const last = status.last_request;
  return (
    <div>
      <Row label="Last request">
        <span className="mr-2">{formatDate(last.at)}</span>
        <StatusBadge status={last.http_status} /> <span className="ml-1 font-mono text-xs">{last.model}</span>
        {last.error && <div className="mt-1 text-red-700 text-xs">{last.error}</div>}
      </Row>
      <Row label="Last success">{formatDate(status.last_success_at ?? null)}</Row>
      <Row label="Credential used">
        <AuthSource source={status.api_key_source} />
      </Row>
      <Row label="Claude Code CLI">{status.claude_code_version ?? "—"}</Row>
    </div>
  );
}

export default function ClaudeCodePage() {
  const [data, setData] = useState<ClaudeCodeInfo | null>(null);
  const [loadError, setLoadError] = useState<string | null>(null);
  const [token, setToken] = useState("");
  const [busy, setBusy] = useState(false);
  const [message, setMessage] = useState<{ ok: boolean; text: string } | null>(null);
  const [refreshing, setRefreshing] = useState(false);
  const [checkedAt, setCheckedAt] = useState<string | null>(null);

  const load = useCallback(async () => {
    setRefreshing(true);
    try {
      const result = await fetchClaudeCode();
      if ("error" in result) {
        setLoadError(result.error);
      } else {
        setLoadError(null);
        setData(result);
        // Only a successful check counts: after a failure the error banner says so.
        setCheckedAt(new Date().toISOString());
      }
    } catch {
      setLoadError("Could not reach the viewer's API");
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    load();
    const timer = setInterval(load, REFRESH_MS);
    return () => clearInterval(timer);
  }, [load]);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    setBusy(true);
    setMessage(null);
    const result = await saveClaudeCodeToken(token);
    setBusy(false);
    if ("error" in result) {
      setMessage({ ok: false, text: result.error });
      return;
    }
    setData(result);
    setToken("");
    setMessage({ ok: true, text: "Saved. The proxy picks it up within about 15 seconds." });
  }

  async function remove() {
    if (!window.confirm("Remove the saved token? anthropic/ requests will fail with 503 until a new one is saved.")) return;
    setBusy(true);
    setMessage(null);
    const result = await deleteClaudeCodeToken();
    setBusy(false);
    if ("error" in result) {
      setMessage({ ok: false, text: result.error });
      return;
    }
    setData(result);
    setMessage({ ok: true, text: "Token removed." });
  }

  const saved = data?.token.saved ?? false;

  return (
    <div className="max-w-3xl">
      <div className="flex items-start justify-between gap-4 mb-6">
        <div>
          <h1 className="text-xl font-semibold mb-1">Claude Code</h1>
          <p className="text-sm text-zinc-500">
            <span className="font-mono">anthropic/&lt;model&gt;</span> requests run through Claude Code (the Agent SDK)
            on your Claude subscription, authenticated with the token saved below.
          </p>
        </div>
        <div className="flex items-center gap-3 shrink-0 pt-1">
          {checkedAt && <span className="text-xs text-zinc-400">Checked {formatDate(checkedAt)}</span>}
          <button
            type="button"
            onClick={() => load()}
            disabled={refreshing}
            className="px-3 py-1 text-xs border rounded hover:bg-zinc-100 disabled:opacity-40"
          >
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
        </div>
      </div>

      {loadError && (
        <div className="mb-4 border border-red-200 bg-red-50 text-red-800 rounded-lg p-3 text-sm">{loadError}</div>
      )}

      <section className="border rounded-lg p-4 mb-6">
        <h2 className="text-sm font-medium text-zinc-500 mb-3">Subscription usage</h2>
        {data === null ? (
          <p className="text-sm text-zinc-400">Loading…</p>
        ) : (
          <SubscriptionUsage
            status={data.status}
            statusline={data.statusline}
            tokenBuckets={data.token_buckets ?? []}
            previousWeek={data.previous_week ?? null}
          />
        )}
      </section>

      <section className="border rounded-lg p-4 mb-6">
        <h2 className="text-sm font-medium text-zinc-500 mb-1">Proxy status</h2>
        <p className="text-xs text-zinc-400 mb-3">
          Updated after each <span className="font-mono">anthropic/</span> request that runs Claude Code (cache hits
          don&apos;t).
        </p>
        {data === null ? <p className="text-sm text-zinc-400">Loading…</p> : <ProxyStatus status={data.status} />}
      </section>

      <section className="border rounded-lg p-4">
        <h2 className="text-sm font-medium text-zinc-500 mb-3">Authentication</h2>
        <Row label="Subscription token">
          {data === null ? (
            <span className="text-zinc-400">Loading…</span>
          ) : saved ? (
            <span>
              <Pill tone="green">Saved</Pill> <span className="ml-1 font-mono text-xs">{data.token.masked}</span>
            </span>
          ) : (
            <Pill tone="red">Not saved</Pill>
          )}
        </Row>
        {saved && <Row label="Saved at">{formatDate(data?.token.saved_at ?? null)}</Row>}

        <form onSubmit={save} className="mt-4">
          <label htmlFor="token" className="block text-sm text-zinc-600 mb-1">
            {saved ? "Replace the token" : "Paste a token"}
          </label>
          <input
            id="token"
            type="password"
            autoComplete="off"
            spellCheck={false}
            value={token}
            onChange={(e) => setToken(e.target.value)}
            placeholder="sk-ant-oat01-…"
            className="w-full border rounded px-2 py-1.5 text-sm font-mono bg-white"
          />
          <div className="mt-2 flex items-center gap-2">
            <button
              type="submit"
              disabled={busy || !token.trim()}
              className="px-3 py-1 text-sm rounded bg-zinc-900 text-white disabled:opacity-40"
            >
              Save
            </button>
            {saved && (
              <button
                type="button"
                onClick={remove}
                disabled={busy}
                className="px-3 py-1 text-sm border rounded hover:bg-zinc-100 disabled:opacity-30"
              >
                Remove
              </button>
            )}
            {message && (
              <span className={`text-sm ${message.ok ? "text-green-700" : "text-red-700"}`}>{message.text}</span>
            )}
          </div>
        </form>

        <div className="mt-5 text-sm text-zinc-600">
          <div className="font-medium text-zinc-700 mb-1">Getting a token</div>
          <ol className="list-decimal ml-5 space-y-1">
            <li>
              On a computer with a browser, run <code className="font-mono bg-zinc-100 px-1 rounded">claude setup-token</code>.
              It needs a Claude Pro or Max plan.
            </li>
            <li>Approve access in the browser. The token prints in the terminal and lasts one year.</li>
            <li>Paste it above and save. It is never shown again, only its last four characters.</li>
          </ol>
          <p className="mt-2 text-xs text-zinc-400">
            The dashboard has no login: anyone who can open it can replace the token. An API key is refused here; the
            proxy never uses one for anthropic/ requests.
          </p>
        </div>
      </section>
    </div>
  );
}
