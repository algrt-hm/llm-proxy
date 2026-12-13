"use client";

import { useCallback, useEffect, useState } from "react";
import { deleteClaudeCodeToken, fetchClaudeCode, saveClaudeCodeToken } from "@/lib/api";
import type { ClaudeCodeInfo, ClaudeCodeStatus } from "@/lib/types";
import { formatAge, formatDate } from "@/lib/utils";
import StatusBadge from "@/components/StatusBadge";

const REFRESH_MS = 30_000;

const WINDOW_LABELS: Record<string, string> = {
  five_hour: "5-hour window",
  seven_day: "7-day window",
  seven_day_opus: "7-day window (Opus)",
  seven_day_sonnet: "7-day window (Sonnet)",
  seven_day_overage_included: "7-day window (incl. extra usage)",
  overage: "Extra usage",
};

function Pill({ tone, children }: { tone: "green" | "amber" | "red" | "zinc"; children: React.ReactNode }) {
  const colors = {
    green: "bg-green-100 text-green-800",
    amber: "bg-amber-100 text-amber-800",
    red: "bg-red-100 text-red-800",
    zinc: "bg-zinc-100 text-zinc-600",
  }[tone];
  return <span className={`inline-block px-2 py-0.5 rounded text-xs font-medium ${colors}`}>{children}</span>;
}

function Row({ label, children }: { label: string; children: React.ReactNode }) {
  return (
    <div className="flex gap-4 py-1.5 text-sm border-b border-zinc-100 last:border-0">
      <div className="w-44 shrink-0 text-zinc-500">{label}</div>
      <div className="min-w-0 break-words">{children}</div>
    </div>
  );
}

function windowTone(status: string | null, utilization: number | null): "green" | "amber" | "red" | "zinc" {
  if (status === "rejected") return "red";
  if (status === "allowed_warning" || (utilization ?? 0) >= 0.8) return "amber";
  if (status === "allowed") return "green";
  return "zinc";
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

function ProxyStatus({ status }: { status: ClaudeCodeStatus | null }) {
  if (!status?.last_request) {
    return <p className="text-sm text-zinc-400">No anthropic/ requests since the proxy started reporting.</p>;
  }
  const last = status.last_request;
  const limit = status.rate_limit;
  const windows = Object.entries(limit?.windows ?? {});
  const now = Date.now();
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
      {limit && (
        <Row label="Usage limits">
          {windows.length === 0 ? (
            <span>
              <Pill tone={windowTone(limit.status, limit.utilization)}>{limit.status}</Pill>{" "}
              {limit.type && <span className="text-zinc-500">{WINDOW_LABELS[limit.type] ?? limit.type}</span>}
            </span>
          ) : (
            <table className="text-sm">
              <tbody>
                {windows.map(([name, w]) => {
                  // The window has started again since this reading, so its figure is out of date.
                  const reset = w.resets_at !== null && new Date(w.resets_at).getTime() <= now;
                  return (
                    <tr key={name}>
                      <td className="pr-4 py-0.5 text-zinc-600">{WINDOW_LABELS[name] ?? name}</td>
                      <td className="pr-4 py-0.5">
                        {reset ? (
                          <Pill tone="zinc">reset</Pill>
                        ) : (
                          <Pill tone={windowTone(w.status, w.utilization)}>
                            {w.utilization === null ? w.status ?? "—" : `${Math.round(w.utilization * 100)}% used`}
                          </Pill>
                        )}
                      </td>
                      <td className="py-0.5 text-zinc-500">
                        {reset ? `reset ${formatDate(w.resets_at)}` : `resets ${formatDate(w.resets_at)}`}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          )}
          <div className="mt-1 text-xs text-zinc-400">
            From the last request, {formatAge(limit.seen_at, now)} ({formatDate(limit.seen_at)}). Your other Claude use
            (claude.ai, Claude Code) counts against the same limits but only shows here after the next anthropic/
            request.
          </div>
        </Row>
      )}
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
      <h1 className="text-xl font-semibold mb-1">Claude Code</h1>
      <p className="text-sm text-zinc-500 mb-6">
        <span className="font-mono">anthropic/&lt;model&gt;</span> requests run through Claude Code (the Agent SDK) on
        your Claude subscription, authenticated with the token saved here.
      </p>

      {loadError && (
        <div className="mb-4 border border-red-200 bg-red-50 text-red-800 rounded-lg p-3 text-sm">{loadError}</div>
      )}

      <section className="border rounded-lg p-4 mb-6">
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

      <section className="border rounded-lg p-4">
        <div className="flex items-center justify-between mb-1">
          <h2 className="text-sm font-medium text-zinc-500">Proxy status</h2>
          <div className="flex items-center gap-3">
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
        <p className="text-xs text-zinc-400 mb-3">
          Refresh re-reads what the proxy saved. The proxy updates it after each anthropic/ request that runs Claude
          Code (cache hits don&apos;t), because usage only comes back with a request: the subscription token can&apos;t
          read the usage endpoint.
        </p>
        {data === null ? <p className="text-sm text-zinc-400">Loading…</p> : <ProxyStatus status={data.status} />}
      </section>
    </div>
  );
}
