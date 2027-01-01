import { MATCH_END, MATCH_START } from "@/lib/search-markers";

/** A search result's passage, with its matches highlighted. */
export default function SearchSnippet({ text }: { text: string }) {
  // Every part but the first starts with a match.
  const [before, ...parts] = text.split(MATCH_START);
  return (
    <>
      {before}
      {parts.map((part, i) => {
        const [match, ...after] = part.split(MATCH_END);
        return (
          <span key={i}>
            <mark className="bg-yellow-200 text-zinc-900 rounded-sm">{match}</mark>
            {after.join("")}
          </span>
        );
      })}
    </>
  );
}
