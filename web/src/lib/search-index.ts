import { chmodSync, mkdirSync } from "node:fs";
import { dirname } from "node:path";
import { DatabaseSync, type SQLInputValue } from "node:sqlite";
import { MATCH_END, MATCH_START } from "./search-markers.ts";

// Full-text index of the traces, ranked with BM25 by SQLite's FTS5. Postgres
// has no BM25 without an extension, so the viewer keeps this local copy of the
// text; trace-search.ts fills it. It can be deleted at any time: it is rebuilt.

const SNIPPET_TOKENS = 24;

/** Part of the file name: raise it when the tables or the extracted text change, to start a new index. */
export const INDEX_VERSION = 1;

// Fields that hold the same few words in every trace.
const SKIPPED_KEYS = new Set(["$type", "object", "role", "finish_reason", "native_finish_reason", "system_fingerprint"]);
// Images, base64 embeddings and encrypted reasoning.
const BLOB_RE = /[A-Za-z0-9+/_-]{200,}={0,2}/g;

/** The searchable text of a stored payload: its JSON string values, without numbers (embeddings) or blobs. */
export function extractText(json: string | null): string {
  if (!json) return "";
  let root: unknown;
  try {
    root = JSON.parse(json);
  } catch {
    root = json;
  }
  const parts: string[] = [];
  const walk = (value: unknown): void => {
    if (typeof value === "string") {
      if (value) parts.push(value.replace(BLOB_RE, " "));
    } else if (Array.isArray(value)) {
      for (const item of value) walk(item);
    } else if (value !== null && typeof value === "object") {
      for (const [key, item] of Object.entries(value)) {
        if (!SKIPPED_KEYS.has(key)) walk(item);
      }
    }
  };
  walk(root);
  return parts.join("\n").replaceAll(MATCH_START, " ").replaceAll(MATCH_END, " ");
}

/**
 * What the user typed as an FTS5 query: every word must match, "quoted words"
 * match as a phrase, -word excludes and word* matches a prefix. Everything is
 * quoted, so FTS5's own syntax can't cause errors. null when there is nothing
 * to look for.
 */
export function toFtsQuery(input: string): string | null {
  const wanted: string[] = [];
  const excluded: string[] = [];
  for (const [, minus, phrase, word] of input.matchAll(/(?<!\S)(-?)(?:"([^"]*)"?|(\S+))/g)) {
    const term = phrase ?? word;
    if (!/[\p{L}\p{N}]/u.test(term)) continue;
    const prefix = phrase === undefined && term.endsWith("*") ? "*" : "";
    (minus ? excluded : wanted).push(`"${term.replace(/["\0]/g, " ")}"${prefix}`);
  }
  if (wanted.length === 0) return null;
  const query = `(${wanted.join(" AND ")})`;
  return excluded.length > 0 ? `${query} NOT (${excluded.join(" OR ")})` : query;
}

export interface IndexedTrace {
  id: number;
  request_id: string;
  created_at: Date;
  provider: string;
  model: string;
  status_code: number | null;
  request_json: string | null;
  response_json: string | null;
  error: string | null;
}

/** As the filters of GET /api/traces. */
export interface SearchFilters {
  provider?: string | null;
  model?: string | null;
  status?: string | null;
  excludeEmbeddings?: boolean;
  since?: Date | null;
  until?: Date | null;
}

export interface SearchHit {
  id: number;
  snippet: string;
}

export class SearchIndex {
  private db: DatabaseSync;

  constructor(path: string) {
    if (path !== ":memory:") mkdirSync(dirname(path), { recursive: true, mode: 0o700 });
    this.db = new DatabaseSync(path);
    // It holds the full text of the traces.
    if (path !== ":memory:") chmodSync(path, 0o600);
    this.db.exec(`
      PRAGMA busy_timeout = 5000;
      PRAGMA journal_mode = WAL;
      PRAGMA synchronous = NORMAL;
      CREATE TABLE IF NOT EXISTS indexed (
        id INTEGER PRIMARY KEY,
        created_at INTEGER NOT NULL,
        provider TEXT NOT NULL,
        model TEXT NOT NULL,
        status_code INTEGER
      );
      CREATE VIRTUAL TABLE IF NOT EXISTS trace_text USING fts5(
        request, response, error, model, request_id, tokenize = 'porter unicode61'
      );
    `);
  }

  close(): void {
    this.db.close();
  }

  ids(): Set<number> {
    return new Set(this.db.prepare("SELECT id FROM indexed").all().map((r) => Number(r.id)));
  }

  private transaction(run: () => void): void {
    this.db.exec("BEGIN IMMEDIATE");
    try {
      run();
      this.db.exec("COMMIT");
    } catch (err) {
      this.db.exec("ROLLBACK");
      throw err;
    }
  }

  add(traces: IndexedTrace[]): void {
    const addRow = this.db.prepare("INSERT INTO indexed VALUES (?, ?, ?, ?, ?) ON CONFLICT DO NOTHING");
    const addText = this.db.prepare(
      "INSERT INTO trace_text (rowid, request, response, error, model, request_id) VALUES (?, ?, ?, ?, ?, ?)"
    );
    this.transaction(() => {
      for (const t of traces) {
        const { changes } = addRow.run(t.id, t.created_at.getTime(), t.provider, t.model, t.status_code);
        // Another viewer process sharing the file may have added it already.
        if (Number(changes) === 0) continue;
        addText.run(
          t.id,
          extractText(t.request_json),
          extractText(t.response_json),
          t.error ?? "",
          `${t.provider} ${t.model}`,
          t.request_id
        );
      }
    });
  }

  remove(ids: number[]): void {
    const removeRow = this.db.prepare("DELETE FROM indexed WHERE id = ?");
    const removeText = this.db.prepare("DELETE FROM trace_text WHERE rowid = ?");
    this.transaction(() => {
      for (const id of ids) {
        removeText.run(id);
        removeRow.run(id);
      }
    });
  }

  /** One page of matches, best first. *query* comes from toFtsQuery. */
  search(query: string, filters: SearchFilters, limit: number, offset: number): { total: number; hits: SearchHit[] } {
    const conditions = ["trace_text MATCH ?"];
    const params: SQLInputValue[] = [query];
    const where = (condition: string, ...values: SQLInputValue[]) => {
      conditions.push(condition);
      params.push(...values);
    };
    if (filters.provider) where("i.provider = ?", filters.provider);
    if (filters.model) where("i.model = ?", filters.model);
    if (filters.status === "ok") where("i.status_code >= 200 AND i.status_code < 300");
    if (filters.status === "error") where("(i.status_code IS NULL OR i.status_code >= 400)");
    if (filters.excludeEmbeddings) where("i.model NOT LIKE '%embedding%'");
    if (filters.since) where("i.created_at >= ?", filters.since.getTime());
    if (filters.until) where("i.created_at <= ?", filters.until.getTime());
    const from = `FROM trace_text JOIN indexed i ON i.id = trace_text.rowid WHERE ${conditions.join(" AND ")}`;

    const total = Number(this.db.prepare(`SELECT COUNT(*) AS n ${from}`).get(...params)?.n);
    // bm25() is lower for better matches.
    const ids = this.db
      .prepare(`SELECT i.id ${from} ORDER BY bm25(trace_text), i.id DESC LIMIT ? OFFSET ?`)
      .all(...params, limit, offset)
      .map((r) => Number(r.id));

    // Separately, as snippets are slow and this way only the page's are made.
    const snippet = this.db.prepare(
      `SELECT snippet(trace_text, -1, ?, ?, '…', ${SNIPPET_TOKENS}) AS s FROM trace_text WHERE trace_text MATCH ? AND rowid = ?`
    );
    // BigInt, as node:sqlite binds numbers as REAL, and next to MATCH FTS5 ignores a rowid that isn't an INTEGER.
    const hits = ids.map((id) => ({
      id,
      snippet: String(snippet.get(MATCH_START, MATCH_END, query, BigInt(id))?.s ?? ""),
    }));
    return { total, hits };
  }
}
