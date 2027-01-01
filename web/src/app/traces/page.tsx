"use client";

import { Suspense, useEffect, useState, useCallback } from "react";
import { useSearchParams, useRouter } from "next/navigation";
import { fetchTraces, searchTraces } from "@/lib/api";
import type { PaginatedResponse, TraceListItem, TraceSearchItem, TraceSearchResponse } from "@/lib/types";
import TraceFilters from "@/components/TraceFilters";
import TraceSearchBox from "@/components/TraceSearchBox";
import TraceTable from "@/components/TraceTable";
import TraceDetailPanel from "@/components/TraceDetailPanel";
import Pagination from "@/components/Pagination";
import { type TimeRangeValue, timeRangeToSince } from "@/lib/constants";

const PAGE_SIZE = 50;
const INDEXING_POLL_MS = 1000;

function TracesContent() {
  const router = useRouter();
  const searchParams = useSearchParams();

  const query = searchParams.get("q") || "";
  const provider = searchParams.get("provider") || "";
  const model = searchParams.get("model") || "";
  const statusFilter = searchParams.get("status") || "";
  const timeRange = (searchParams.get("range") || "24h") as TimeRangeValue;
  const excludeEmbeddings = searchParams.get("hide_emb") !== "0";
  const offset = parseInt(searchParams.get("offset") || "0", 10);

  const [traces, setTraces] = useState<(TraceListItem | TraceSearchItem)[]>([]);
  const [total, setTotal] = useState(0);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState<string | null>(null);
  const [indexing, setIndexing] = useState<TraceSearchResponse["indexing"]>(null);
  const [selectedId, setSelectedId] = useState<number | null>(null);

  const updateParams = useCallback(
    (updates: Record<string, string>) => {
      const params = new URLSearchParams(searchParams.toString());
      for (const [key, value] of Object.entries(updates)) {
        if (value) {
          params.set(key, value);
        } else {
          params.delete(key);
        }
      }
      router.push(`/traces?${params.toString()}`);
    },
    [router, searchParams]
  );

  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const params = {
      limit: PAGE_SIZE,
      offset,
      provider: provider || undefined,
      model: model || undefined,
      status_filter: statusFilter || undefined,
      exclude_embeddings: excludeEmbeddings ? "1" : undefined,
      since: timeRangeToSince(timeRange),
    };

    const load = async () => {
      try {
        const data: TraceSearchResponse | PaginatedResponse<TraceListItem> | { error: string } = query
          ? await searchTraces({ ...params, q: query }, controller.signal)
          : await fetchTraces(params);
        if (controller.signal.aborted) return;
        const failed = "error" in data;
        const progress = "indexing" in data ? (data as TraceSearchResponse).indexing : null;
        setError(failed ? data.error : null);
        setTraces(failed ? [] : data.items);
        setTotal(failed ? 0 : data.total);
        setIndexing(progress);
        // Traces are still being added to the index: search again for the rest.
        if (progress) timer = setTimeout(load, INDEXING_POLL_MS);
      } catch {
        if (controller.signal.aborted) return;
        setError("Could not reach the trace viewer.");
        setTraces([]);
        setTotal(0);
        setIndexing(null);
      }
      setLoading(false);
    };

    setLoading(true);
    load();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [query, provider, model, statusFilter, timeRange, excludeEmbeddings, offset]);

  return (
    <div>
      <h1 className="text-xl font-semibold mb-4">Traces</h1>
      <TraceSearchBox key={query} query={query} onSearch={(v) => updateParams({ q: v, offset: "0" })} />
      <TraceFilters
        provider={provider}
        model={model}
        statusFilter={statusFilter}
        timeRange={timeRange}
        onProviderChange={(v) => updateParams({ provider: v, model: "", offset: "0" })}
        onModelChange={(v) => updateParams({ model: v, offset: "0" })}
        onStatusChange={(v) => updateParams({ status: v, offset: "0" })}
        excludeEmbeddings={excludeEmbeddings}
        onTimeRangeChange={(v) => updateParams({ range: v, offset: "0" })}
        onExcludeEmbeddingsChange={(v) => updateParams({ hide_emb: v ? "" : "0", offset: "0" })}
      />
      {error && <p className="text-sm text-red-600 mb-3">{error}</p>}
      {query && !error && (
        <p className="text-sm text-zinc-500 mb-3" aria-live="polite">
          {loading ? "Searching…" : `${total.toLocaleString()} matching ${total === 1 ? "trace" : "traces"}, best match first`}
          {indexing &&
            ` · indexing ${indexing.indexed.toLocaleString()} of ${indexing.total.toLocaleString()} traces, more may follow`}
          {!loading && timeRange !== "all" && (
            <>
              {` · last ${timeRange} only `}
              <button
                onClick={() => updateParams({ range: "all", offset: "0" })}
                className="text-blue-600 hover:underline"
              >
                Search all time
              </button>
            </>
          )}
        </p>
      )}
      <div className="flex gap-4">
        <div className={selectedId ? "w-1/2" : "w-full"}>
          <TraceTable
            traces={traces}
            selectedId={selectedId}
            onSelect={setSelectedId}
          />
          <Pagination
            total={total}
            limit={PAGE_SIZE}
            offset={offset}
            onChange={(o) => updateParams({ offset: String(o) })}
          />
        </div>
        {selectedId && (
          <div className="w-1/2 border-l pl-4 overflow-y-auto max-h-[calc(100vh-12rem)]">
            <TraceDetailPanel traceId={selectedId} />
          </div>
        )}
      </div>
    </div>
  );
}

export default function TracesPage() {
  return (
    <Suspense fallback={<p className="text-zinc-400 p-8">Loading...</p>}>
      <TracesContent />
    </Suspense>
  );
}
