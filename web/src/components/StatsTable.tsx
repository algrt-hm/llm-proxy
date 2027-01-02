import type { ProviderModelStat } from "@/lib/types";
import {
  formatCost,
  formatLatency,
  formatTokens,
  successRate,
} from "@/lib/utils";
import { PROVIDER_COLORS } from "@/lib/constants";
import ProviderBadge from "./ProviderBadge";

const NONE = <span className="text-zinc-400">—</span>;

// Tooltip for an Est. Cost cell, by where the figure came from.
const COST_NOTES: Record<NonNullable<ProviderModelStat["cost_source"]>, string> = {
  reported: "As charged (usage.cost)",
  partial: "As charged, for the calls that reported a cost; the rest are not included",
  estimated: "Estimated from models.dev rates",
  per_call: "Brave plan price per successful call",
  free: "Free API",
};

interface StatsTableProps {
  stats: ProviderModelStat[];
  showModelIn?: boolean;
  /** On when the rows are split by requested effort. */
  showEffort?: boolean;
  /** Off when the rows hold successful calls only: every row would read 100%. */
  showSuccess?: boolean;
}

export default function StatsTable({
  stats,
  showModelIn = false,
  showEffort = false,
  showSuccess = true,
}: StatsTableProps) {
  if (stats.length === 0) {
    return (
      <p className="text-zinc-400 text-sm py-8 text-center">No data</p>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-left text-zinc-500">
            <th className="py-2 pr-3 font-medium">Provider</th>
            <th className="py-2 pr-3 font-medium">Model (out)</th>
            {showModelIn && <th className="py-2 pr-3 font-medium">Model (in)</th>}
            {showEffort && (
              <th
                className="py-2 pr-3 font-medium"
                title="Reasoning effort as requested or, when none was sent, the model's own default. none, off: no reasoning (off: switched off by the request). on: reasoning on, for a model without effort levels. default: none was sent and the model's default isn't known"
              >
                Effort (in)
              </th>
            )}
            <th className="py-2 pr-3 font-medium text-right">Traces</th>
            <th className="py-2 pr-3 font-medium text-right">Avg Latency</th>
            {showSuccess && <th className="py-2 pr-3 font-medium text-right">Success</th>}
            <th className="py-2 pr-3 font-medium text-right">Tok In</th>
            <th className="py-2 pr-3 font-medium text-right">Tok Out</th>
            <th className="py-2 pr-3 font-medium text-right">Tok Total</th>
            <th className="py-2 pr-3 font-medium text-right">Tok Think</th>
            <th
              className="py-2 pr-3 font-medium text-right"
              title="Prompt tokens read from the provider's cache (cached_tokens)"
            >
              Cached (in)
            </th>
            <th
              className="py-2 pr-3 font-medium text-right"
              title="Prompt tokens written to the provider's cache (cache_write_tokens)"
            >
              Cached (out)
            </th>
            <th
              className="py-2 pr-3 font-medium text-right"
              title="USD. OpenRouter, Perplexity: as charged. Brave: plan price per call. Free REST APIs: $0. Others: token counts × models.dev base rates (no long-context tiers); for Anthropic, which runs on the Claude subscription via Claude Code, that is the API price the subscription covered"
            >
              Est. Cost
            </th>
          </tr>
        </thead>
        <tbody>
          {stats.map((s) => {
            // Brave and the REST upstreams: tiktoken counts in and out, but
            // no thinking or prompt cache to report.
            const passThrough = !(s.provider in PROVIDER_COLORS);
            return (
              <tr
                key={`${s.provider}-${s.model ?? ""}-${s.model_out ?? ""}-${s.effort ?? ""}`}
                className="border-b border-zinc-100"
              >
                <td className="py-2 pr-3">
                  <ProviderBadge provider={s.provider} />
                </td>
                <td className="py-2 pr-3 font-mono text-xs">
                  {s.model_out ?? NONE}
                </td>
                {showModelIn && (
                  <td className="py-2 pr-3 font-mono text-xs">
                    {s.model ?? NONE}
                  </td>
                )}
                {showEffort && (
                  <td className="py-2 pr-3 font-mono text-xs">
                    {s.effort === "default" ? (
                      <span className="text-zinc-400">default</span>
                    ) : (
                      s.effort ?? NONE
                    )}
                  </td>
                )}
                <td className="py-2 pr-3 text-right">{s.traces}</td>
                <td className="py-2 pr-3 text-right">
                  {formatLatency(s.avg_ms)}
                </td>
                {showSuccess && (
                  <td className="py-2 pr-3 text-right">
                    {successRate(s.ok, s.traces)}
                  </td>
                )}
                <td className="py-2 pr-3 text-right">
                  {formatTokens(s.tok_in)}
                </td>
                <td
                  className="py-2 pr-3 text-right"
                  title={
                    s.decision_only
                      ? "Decision model: answers with probabilities, generates no text"
                      : undefined
                  }
                >
                  {s.decision_only ? NONE : formatTokens(s.tok_out)}
                </td>
                <td className="py-2 pr-3 text-right">
                  {formatTokens(s.tok_total)}
                </td>
                <td className="py-2 pr-3 text-right">
                  {passThrough ? NONE : formatTokens(s.tok_think)}
                </td>
                <td className="py-2 pr-3 text-right">
                  {passThrough ? NONE : formatTokens(s.tok_cached_in)}
                </td>
                <td className="py-2 pr-3 text-right">
                  {passThrough ? NONE : formatTokens(s.tok_cached_out)}
                </td>
                <td
                  className="py-2 pr-3 text-right"
                  title={
                    s.cost_source ? COST_NOTES[s.cost_source] : "No pricing for this model"
                  }
                >
                  {s.cost === null ? NONE : formatCost(s.cost)}
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
