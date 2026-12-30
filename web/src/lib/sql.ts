import { CLAUDE_CODE_SINCE, MODEL_DEFAULTS } from "./model-defaults";

/**
 * Safe `response_json` -> `jsonb` LATERAL subquery for Postgres 16+.
 *
 * Each response is parsed once (`OFFSET 0` keeps the planner from inlining it
 * into every expression that reads `alias`). Postgres jsonb rejects `\u0000`
 * escapes, so text containing one is checked: cast as is when the match was a
 * literal `\\u0000` (still valid), else with `\u0000` stripped, else NULL
 * rather than failing the whole query.
 *
 * `when` limits parsing to the rows that need it; the others get NULL.
 */
export function parseJsonbLateral(column: string, alias = "r", when?: string): string {
  const stripped = `replace(${column}, '\\u0000', '')`;
  return `LATERAL (SELECT CASE
    WHEN ${column} IS NULL${when ? ` OR (${when}) IS NOT TRUE` : ""} THEN NULL
    WHEN strpos(${column}, '\\u0000') = 0 THEN ${column}::jsonb
    WHEN pg_input_is_valid(${column}, 'jsonb') THEN ${column}::jsonb
    WHEN pg_input_is_valid(${stripped}, 'jsonb') THEN ${stripped}::jsonb
  END AS ${alias} OFFSET 0) parsed_${alias}`;
}

/** A trace's key in MODEL_DEFAULTS. */
const MODEL_KEY = `CASE WHEN provider = 'anthropic' AND created_at < '${CLAUDE_CODE_SINCE}'
          THEN 'anthropic-api' ELSE provider END
          || '/' || regexp_replace(model, '-([0-9]{4}-[0-9]{2}-[0-9]{2}|[0-9]{8})$', '')`;

/**
 * Reasoning effort as requested (responses don't report one): the effort sent,
 * `off` when reasoning was switched off without one, the model's
 * own default when neither was sent and it is in MODEL_DEFAULTS, else
 * `default`, and NULL for embeddings and the pass-throughs.
 *
 * `lateral` goes in FROM after `traces`; `column` reads its result. Requests
 * are large, so only those with one of these keys are parsed (inside message
 * text the quotes are escaped, so it rarely matches). Leave both out when the
 * effort isn't needed. `llmParam` is the placeholder for the LLM providers.
 */
export function requestEffort(llmParam: string): { lateral: string; column: string } {
  const defaults = Object.entries(MODEL_DEFAULTS)
    .map(([model, { effort }]) => `WHEN '${model}' THEN '${effort}'`)
    .join(" ");
  return {
    lateral: parseJsonbLateral(
      "request_json",
      "q",
      `provider = ANY(${llmParam}) AND (
        strpos(request_json, '"reasoning_effort"') > 0
        OR strpos(request_json, '"reasoning"') > 0
        OR strpos(request_json, '"thinking"') > 0)`
    ),
    column: `CASE WHEN provider = ANY(${llmParam}) AND model NOT ILIKE '%embed%' THEN COALESCE(
        NULLIF(lower(trim(q ->> 'reasoning_effort')), ''),
        NULLIF(lower(trim(q #>> '{reasoning,effort}')), ''),
        CASE WHEN q #>> '{reasoning,enabled}' = 'false' OR q #>> '{thinking,type}' = 'disabled' THEN 'off' END,
        CASE ${MODEL_KEY}
          ${defaults} ELSE 'default' END) END`,
  };
}

/** A number at that path in the response (parsed as `r`), else null: a bad cast would fail the whole query. */
const num = (path: string) =>
  `CASE WHEN jsonb_typeof(r #> '${path}') = 'number' THEN (r #>> '${path}')::numeric END`;

/** Tokens in and out, reasoning included: some providers only count it in the total. */
export const TOKENS_IN = num("{usage,prompt_tokens}");
export const TOKENS_OUT = `GREATEST(${num("{usage,completion_tokens}")},
          ${num("{usage,total_tokens}")} - ${num("{usage,prompt_tokens}")})`;

/**
 * Whether the response (parsed as `r`) reports any reasoning: `yes`, `no`, or
 * `unknown` when it doesn't say; NULL for embeddings and the pass-throughs.
 * Gemini reports no reasoning tokens, but its total exceeds prompt + completion.
 * A response that doesn't say is `no` if its model only reasons when asked to
 * and the request didn't mention reasoning.
 */
export function reportedReasoning(llmParam: string): string {
  const tokens = num("{usage,completion_tokens_details,reasoning_tokens}");
  const notByDefault = Object.entries(MODEL_DEFAULTS)
    .filter(([, { reasons }]) => reasons === false)
    .map(([model]) => `'${model}'`)
    .join(", ");
  return `CASE WHEN provider = ANY(${llmParam}) AND model NOT ILIKE '%embed%' THEN CASE
        WHEN ${tokens} > 0
          OR r #>> '{choices,0,message,reasoning_content}' <> ''
          OR r #>> '{choices,0,message,reasoning}' <> '' THEN 'yes'
        WHEN ${tokens} = 0 THEN 'no'
        WHEN ${num("{usage,total_tokens}")}
          > ${num("{usage,prompt_tokens}")} + ${num("{usage,completion_tokens}")} THEN 'yes'
        WHEN ${MODEL_KEY} IN (${notByDefault})
          AND strpos(request_json, '"reasoning_effort"') = 0
          AND strpos(request_json, '"reasoning"') = 0
          AND strpos(request_json, '"thinking"') = 0 THEN 'no'
        ELSE 'unknown' END END`;
}

/**
 * For the latency and speed pages, over a `raw` CTE holding the two above as
 * `effort` and `reasoning`. Whether a request was reasoned about comes from the
 * response, so effort is only the level: one label for all that had none. Some
 * responses leave the reasoning count out when reasoning was switched off.
 */
export const EFFORT_LEVEL = `CASE WHEN raw.effort IN ('off', 'on') THEN 'none' ELSE raw.effort END`;
export const REASONED = `CASE WHEN raw.reasoning = 'unknown' AND raw.effort IN ('off', 'none') THEN 'no'
          ELSE raw.reasoning END`;
