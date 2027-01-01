"use client";

import { useState } from "react";

interface TraceSearchBoxProps {
  /** The search being shown; give the component a key of it, so that the box follows the browser's Back button */
  query: string;
  onSearch: (query: string) => void;
}

export default function TraceSearchBox({ query, onSearch }: TraceSearchBoxProps) {
  const [text, setText] = useState(query);

  return (
    <form
      role="search"
      onSubmit={(e) => {
        e.preventDefault();
        onSearch(text.trim());
      }}
      className="flex items-center gap-2 mb-3"
    >
      <input
        type="search"
        value={text}
        onChange={(e) => setText(e.target.value)}
        placeholder="Search requests, responses and errors"
        aria-label="Search traces"
        title={'Every word must match. "quoted words" match as a phrase, -word excludes, word* matches a prefix.'}
        className="border rounded px-2 py-1 text-sm bg-white w-full max-w-xl"
      />
      <button type="submit" className="px-3 py-1 border rounded text-sm hover:bg-zinc-100">
        Search
      </button>
      {query && (
        <button
          type="button"
          onClick={() => onSearch("")}
          className="px-3 py-1 text-sm text-zinc-500 hover:text-zinc-900"
        >
          Clear
        </button>
      )}
    </form>
  );
}
