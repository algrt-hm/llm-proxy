"use client";

import { useCallback, useEffect, useState } from "react";
import { fetchBalances } from "@/lib/api";
import type { BalancesResponse } from "@/lib/types";
import { formatDate, formatMoney } from "@/lib/utils";
import ProviderBadge from "@/components/ProviderBadge";

const TH = "py-1.5 pr-4 font-medium text-zinc-500 whitespace-nowrap";

export default function BalancesPage() {
  const [data, setData] = useState<BalancesResponse | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [refreshing, setRefreshing] = useState(true);

  const load = useCallback(async () => {
    setRefreshing(true);
    try {
      const result = await fetchBalances();
      if ("error" in result) {
        setError(result.error);
      } else {
        setError(null);
        setData(result);
      }
    } catch {
      setError("Could not reach the viewer's API.");
    } finally {
      setRefreshing(false);
    }
  }, []);

  useEffect(() => {
    load();
  }, [load]);

  return (
    <div className="max-w-3xl">
      <div className="flex items-start justify-between gap-4 mb-6">
        <div>
          <h1 className="text-xl font-semibold mb-1">Balances</h1>
          <p className="text-sm text-zinc-500">
            Prepaid credit left with each provider that reports it, asked for when you open or refresh this page. OpenAI
            and Cerebras don&apos;t offer this through their APIs.
          </p>
        </div>
        <div className="flex items-center gap-3 shrink-0 pt-1">
          {data && <span className="text-xs text-zinc-400">Checked {formatDate(data.checked_at)}</span>}
          <button
            type="button"
            onClick={load}
            disabled={refreshing}
            className="px-3 py-1 text-xs border rounded hover:bg-zinc-100 disabled:opacity-40"
          >
            {refreshing ? "Refreshing…" : "Refresh"}
          </button>
        </div>
      </div>

      {error && (
        <div className="mb-4 border border-red-200 bg-red-50 text-red-800 rounded-lg p-3 text-sm">
          {error}
          {data && " Showing the last balances loaded."}
        </div>
      )}

      {data ? (
        <section className="border rounded-lg p-4">
          <table className="w-full text-sm">
            <thead>
              <tr className="text-left border-b">
                <th className={TH}>Provider</th>
                <th className={`${TH} text-right`}>Balance</th>
                <th className={`${TH} pl-4`}>Breakdown</th>
              </tr>
            </thead>
            <tbody>
              {data.providers.map(({ provider, balances, error: reason }) =>
                reason !== null ? (
                  <tr key={provider} className="border-b border-zinc-100 last:border-0">
                    <td className="py-2 pr-4">
                      <ProviderBadge provider={provider} />
                    </td>
                    <td className="py-2 pr-4 text-right text-zinc-400">—</td>
                    <td className="py-2 pl-4 text-xs text-red-700 break-all">{reason}</td>
                  </tr>
                ) : (
                  balances.map(({ currency, available, breakdown }) => (
                    <tr key={`${provider} ${currency}`} className="border-b border-zinc-100 last:border-0">
                      <td className="py-2 pr-4">
                        <ProviderBadge provider={provider} />
                      </td>
                      <td
                        className={`py-2 pr-4 text-right text-base font-semibold tabular-nums ${
                          available <= 0 ? "text-red-700" : ""
                        }`}
                      >
                        {formatMoney(available, currency)}
                      </td>
                      <td className="py-2 pl-4 text-zinc-500 tabular-nums">
                        {Object.entries(breakdown)
                          .map(([label, amount]) => `${formatMoney(amount, currency)} ${label}`)
                          .join(" · ")}
                      </td>
                    </tr>
                  ))
                )
              )}
            </tbody>
          </table>
        </section>
      ) : (
        !error && <p className="text-sm text-zinc-400">Loading…</p>
      )}
    </div>
  );
}
