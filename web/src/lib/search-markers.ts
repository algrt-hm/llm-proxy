// Wrapped around each match in a search snippet; control characters, so they
// can't clash with the text. Apart from search-index.ts, which the browser can't load.
export const MATCH_START = "\u0002";
export const MATCH_END = "\u0003";
