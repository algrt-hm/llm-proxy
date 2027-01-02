import assert from "node:assert/strict";
import { describe, it } from "node:test";
import { extractText, SearchIndex, toFtsQuery, type IndexedTrace } from "./search-index.ts";
import { MATCH_END, MATCH_START } from "./search-markers.ts";

const NONE = {};

function trace(id: number, request: string, extra: Partial<IndexedTrace> = {}): IndexedTrace {
  return {
    id,
    request_id: `req-${id}`,
    created_at: new Date(Date.UTC(2026, 0, id)),
    provider: "openai",
    model: "gpt-5-nano",
    status_code: 200,
    request_json: JSON.stringify({ messages: [{ role: "user", content: request }] }),
    response_json: null,
    error: null,
    ...extra,
  };
}

function indexOf(...traces: IndexedTrace[]): SearchIndex {
  const index = new SearchIndex(":memory:");
  index.add(traces);
  return index;
}

const find = (index: SearchIndex, input: string, filters = NONE, limit = 50, offset = 0) => {
  const query = toFtsQuery(input);
  assert.ok(query);
  return index.search(query, filters, limit, offset);
};
const ids = (index: SearchIndex, input: string, filters = NONE) => find(index, input, filters).hits.map((h) => h.id);

describe("extractText", () => {
  it("keeps the string values, decoded", () => {
    const json = '{"messages":[{"role":"user","content":"caf\\u00e9\\nau lait"}],"params":[["q","milk"]],"n":3}';
    assert.equal(extractText(json), "café\nau lait\nq\nmilk");
  });
  it("leaves out embeddings and base64", () => {
    const blob = "QUJD".repeat(100);
    const json = JSON.stringify({ embedding: [0.1, 0.2], url: `data:image/png;base64,${blob}==` });
    assert.equal(extractText(json).trim(), "data:image/png;base64,");
  });
  it("takes text that isn't JSON as it is", () => {
    assert.equal(extractText("not json"), "not json");
    assert.equal(extractText(null), "");
  });
});

describe("toFtsQuery", () => {
  it("handles words, phrases, exclusions and prefixes", () => {
    assert.equal(toFtsQuery('red "blue sky" -green yel*'), '("red" AND "blue sky" AND "yel*"*) NOT ("green")');
  });
  it("is null with nothing to look for", () => {
    for (const input of ["", "  ", "-foo", "***", '""']) assert.equal(toFtsQuery(input), null);
  });
  it("never produces a syntax error", () => {
    const index = indexOf(trace(1, "hello"));
    for (const input of ['a"b', '"open', "a AND", "NEAR(x", "col:x", "it's (", "^a*", "a -", '-"x y" z', "\0a"]) {
      assert.doesNotThrow(() => find(index, input), input);
    }
  });
});

describe("SearchIndex", () => {
  it("ranks by BM25: rare words and short texts first", () => {
    const filler = "lorem ipsum dolor sit amet ".repeat(50);
    const index = indexOf(
      trace(1, `${filler} walrus`),
      trace(2, "walrus"),
      trace(3, filler),
      trace(4, "other"),
      trace(5, "other")
    );
    assert.deepEqual(ids(index, "walrus"), [2, 1]);
  });
  it("needs every word, stems, and matches phrases, prefixes and exclusions", () => {
    const index = indexOf(trace(1, "blue sky thinking"), trace(2, "sky so blue"), trace(3, "sky"));
    assert.deepEqual(ids(index, "blue sky").sort(), [1, 2]);
    assert.deepEqual(ids(index, '"blue sky"'), [1]);
    assert.deepEqual(ids(index, "thinks"), [1]);
    assert.deepEqual(ids(index, "thin*"), [1]);
    assert.deepEqual(ids(index, "sky -blue"), [3]);
  });
  it("searches responses, errors, models and request ids", () => {
    const index = indexOf(
      trace(1, "x", { response_json: '{"choices":[{"message":{"content":"marmalade"}}]}' }),
      trace(2, "x", { error: "upstream timeout" }),
      trace(3, "x", { provider: "moonshot", model: "kimi-k3.1-pro" })
    );
    assert.deepEqual(ids(index, "marmalade"), [1]);
    assert.deepEqual(ids(index, "timeout"), [2]);
    assert.deepEqual(ids(index, "kimi-k3.1"), [3]);
    assert.deepEqual(ids(index, "req-2"), [2]);
  });
  it("applies the filters", () => {
    const index = indexOf(
      trace(1, "fox"),
      trace(2, "fox", { provider: "gemini", model: "gemini-3" }),
      trace(3, "fox", { status_code: 500 }),
      trace(4, "fox", { status_code: null }),
      trace(5, "fox", { model: "text-embedding-3-small" }),
      trace(6, "fox", { provider: "local", model: "qwen3-embed-4b" })
    );
    const sorted = (filters: object) => ids(index, "fox", filters).sort();
    assert.deepEqual(sorted({ provider: "gemini" }), [2]);
    assert.deepEqual(sorted({ model: "gpt-5-nano" }), [1, 3, 4]);
    assert.deepEqual(sorted({ status: "ok" }), [1, 2, 5, 6]);
    assert.deepEqual(sorted({ status: "error" }), [3, 4]);
    assert.deepEqual(sorted({ excludeEmbeddings: true }), [1, 2, 3, 4]);
    assert.deepEqual(sorted({ since: new Date(Date.UTC(2026, 0, 4)) }), [4, 5, 6]);
    assert.deepEqual(sorted({ until: new Date(Date.UTC(2026, 0, 2)) }), [1, 2]);
  });
  it("pages through the matches, newest first among equals, and marks them in the snippet", () => {
    const index = indexOf(trace(1, "a fox"), trace(2, "a fox"), trace(3, "a fox"));
    const page = find(index, "fox", NONE, 2, 2);
    assert.equal(page.total, 3);
    assert.deepEqual(page.hits, [{ id: 1, snippet: `a ${MATCH_START}fox${MATCH_END}` }]);
  });
  it("gives each match its own snippet", () => {
    const index = indexOf(trace(1, "red fox"), trace(2, "grey fox"), trace(3, "no match"), trace(4, "arctic fox"));
    const snippets = new Map(find(index, "fox").hits.map((h) => [h.id, h.snippet.split(" ")[0]]));
    assert.deepEqual([...snippets].sort(), [[1, "red"], [2, "grey"], [4, "arctic"]]);
  });
  it("adds a trace once and forgets removed ones", () => {
    const index = indexOf(trace(1, "fox"), trace(2, "fox"));
    index.add([trace(1, "fox")]);
    assert.deepEqual(ids(index, "fox"), [2, 1]);
    index.remove([2]);
    assert.deepEqual(ids(index, "fox"), [1]);
    assert.deepEqual([...index.ids()], [1]);
  });
});
