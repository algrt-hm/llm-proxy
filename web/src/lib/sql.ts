/**
 * Safe `response_json` -> `jsonb` LATERAL subquery for Postgres 16+.
 *
 * Each response is parsed once (`OFFSET 0` keeps the planner from inlining it
 * into every expression that reads `alias`). Postgres jsonb rejects `\u0000`
 * escapes, so text containing one is checked: cast as is when the match was a
 * literal `\\u0000` (still valid), else with `\u0000` stripped, else NULL
 * rather than failing the whole query.
 */
export function parseJsonbLateral(column: string, alias = "r"): string {
  const stripped = `replace(${column}, '\\u0000', '')`;
  return `LATERAL (SELECT CASE
    WHEN ${column} IS NULL THEN NULL
    WHEN strpos(${column}, '\\u0000') = 0 THEN ${column}::jsonb
    WHEN pg_input_is_valid(${column}, 'jsonb') THEN ${column}::jsonb
    WHEN pg_input_is_valid(${stripped}, 'jsonb') THEN ${stripped}::jsonb
  END AS ${alias} OFFSET 0) parsed_${alias}`;
}
