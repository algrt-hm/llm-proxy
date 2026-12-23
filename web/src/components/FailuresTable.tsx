import Link from "next/link";
import type { ApiFailureStat } from "@/lib/types";
import { formatDate } from "@/lib/utils";
import ProviderBadge from "./ProviderBadge";
import StatusBadge from "./StatusBadge";

const NONE = <span className="text-zinc-400">—</span>;

interface FailuresTableProps {
  failures: ApiFailureStat[];
}

export default function FailuresTable({ failures }: FailuresTableProps) {
  if (failures.length === 0) {
    return (
      <p className="text-zinc-400 text-sm py-8 text-center">No API failures</p>
    );
  }

  return (
    <div className="overflow-x-auto">
      <table className="w-full text-sm">
        <thead>
          <tr className="border-b text-left text-zinc-500">
            <th className="py-2 pr-3 font-medium">Provider</th>
            <th className="py-2 pr-3 font-medium">Model (out)</th>
            <th className="py-2 pr-3 font-medium">Status</th>
            <th className="py-2 pr-3 font-medium text-right">Failures</th>
            <th className="py-2 pr-3 font-medium">Last Seen</th>
            <th className="py-2 pr-3 font-medium">Latest Error</th>
            <th className="py-2 font-medium text-right">Trace</th>
          </tr>
        </thead>
        <tbody>
          {failures.map((f) => (
            <tr
              key={`${f.provider}-${f.model}-${f.status_code ?? "null"}`}
              className="border-b border-zinc-100"
            >
              <td className="py-2 pr-3">
                <ProviderBadge provider={f.provider} />
              </td>
              <td
                className="py-2 pr-3 font-mono text-xs max-w-56 truncate"
                title={f.model}
              >
                {f.model || NONE}
              </td>
              <td className="py-2 pr-3">
                <StatusBadge status={f.status_code} />
              </td>
              <td className="py-2 pr-3 text-right tabular-nums">
                {f.count.toLocaleString()}
              </td>
              <td className="py-2 pr-3 text-zinc-500 whitespace-nowrap">
                {formatDate(f.last_seen)}
              </td>
              <td
                className="py-2 pr-3 text-xs text-zinc-600 max-w-md truncate"
                title={f.error ?? undefined}
              >
                {f.error ?? NONE}
              </td>
              <td className="py-2 text-right font-mono whitespace-nowrap">
                <Link
                  href={`/traces/${f.latest_trace_id}`}
                  className="text-blue-600 hover:underline"
                >
                  #{f.latest_trace_id}
                </Link>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}
