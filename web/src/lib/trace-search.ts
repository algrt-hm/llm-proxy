import { createHash } from "node:crypto";
import { join } from "node:path";
import pool from "@/lib/db";
import { INDEX_VERSION, SearchIndex, type IndexedTrace } from "@/lib/search-index";

// Keeps the local search index in step with Postgres, which is only read.

const BATCH_SIZE = 50;
const PARALLEL_FETCHES = 4;
/** How long a search waits for new traces to be indexed before answering with what there is. */
const SYNC_WAIT_MS = 2000;

interface State {
  index: SearchIndex;
  indexed: Set<number>;
  /** Traces in Postgres at the last sync */
  total: number;
  syncing: Promise<void> | null;
}

// On globalThis, so that the dev server's reloads don't open it again.
const shared = globalThis as typeof globalThis & { traceSearch?: State };

/** One file per database, so that pointing the viewer at another one can't mix up their ids. */
function indexPath(): string {
  const url = new URL(process.env.LLM_PROXY_DATABASE_URL!);
  const database = createHash("sha256").update(`${url.host}${url.pathname}`).digest("hex").slice(0, 12);
  const dir = process.env.LLM_PROXY_SEARCH_INDEX_DIR || join(process.cwd(), ".search-index");
  return join(dir, `traces-${database}-v${INDEX_VERSION}.db`);
}

function state(): State {
  if (!shared.traceSearch) {
    const index = new SearchIndex(indexPath());
    shared.traceSearch = { index, indexed: index.ids(), total: 0, syncing: null };
  }
  return shared.traceSearch;
}

async function fetchBatch(ids: number[]): Promise<IndexedTrace[]> {
  const { rows } = await pool.query<IndexedTrace>(
    `SELECT id, request_id, created_at, provider, model, status_code, request_json, response_json, error
     FROM traces WHERE id = ANY($1)`,
    [ids]
  );
  return rows;
}

async function sync(s: State): Promise<void> {
  // Compared in full rather than from the highest id on: ids can be committed out of order.
  const { rows } = await pool.query<{ id: number }>("SELECT id FROM traces ORDER BY id DESC");
  s.total = rows.length;

  const current = new Set(rows.map((r) => r.id));
  const deleted = [...s.indexed].filter((id) => !current.has(id));
  if (deleted.length > 0) {
    s.index.remove(deleted);
    for (const id of deleted) s.indexed.delete(id);
  }

  // Newest first, so that the first ever sync can answer for recent traces early on.
  const missing = rows.map((r) => r.id).filter((id) => !s.indexed.has(id));
  const fetching: Promise<IndexedTrace[]>[] = [];
  let start = 0;
  while (start < missing.length || fetching.length > 0) {
    while (start < missing.length && fetching.length < PARALLEL_FETCHES) {
      const batch = fetchBatch(missing.slice(start, start + BATCH_SIZE));
      // A failure is reported when it is awaited; until then it must not count as unhandled.
      batch.catch(() => {});
      fetching.push(batch);
      start += BATCH_SIZE;
    }
    const traces = await fetching.shift()!;
    s.index.add(traces);
    for (const t of traces) s.indexed.add(t.id);
  }
}

/** The index, with new traces added if that takes no longer than SYNC_WAIT_MS; it goes on in the background. */
export async function syncedIndex(): Promise<{ index: SearchIndex; indexed: number; total: number; syncing: boolean }> {
  const s = state();
  if (!s.syncing) {
    s.syncing = sync(s).finally(() => {
      s.syncing = null;
    });
    s.syncing.catch((err) => console.error("Indexing traces for search failed:", err));
  }
  let timer: NodeJS.Timeout | undefined;
  const timeout = new Promise<void>((resolve) => {
    timer = setTimeout(resolve, SYNC_WAIT_MS);
  });
  await Promise.race([s.syncing, timeout]).finally(() => clearTimeout(timer));
  return { index: s.index, indexed: s.indexed.size, total: s.total, syncing: s.syncing !== null };
}
