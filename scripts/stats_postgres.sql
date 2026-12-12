-- Traces by provider/model, for `make stats-postgres` (same columns as
-- `make stats-sqlite`). Kept out of the makefile so its JSON handling needs no
-- shell escaping; the web dashboard's stats route parses responses the same way.
-- Needs Postgres 16+ (pg_input_is_valid).

WITH t AS (
  SELECT provider, model, latency_ms, status_code,
  -- LLM traces report usage in the response (a number, or null when the
  -- response has some other shape); the pass-throughs have tiktoken counts in
  -- tok_in / tok_out instead.
  COALESCE(CASE WHEN jsonb_typeof(r #> '{usage,prompt_tokens}') = 'number' THEN (r #>> '{usage,prompt_tokens}')::numeric END, tok_in) AS u_in,
  COALESCE(CASE WHEN jsonb_typeof(r #> '{usage,completion_tokens}') = 'number' THEN (r #>> '{usage,completion_tokens}')::numeric END, tok_out) AS u_out,
  COALESCE(CASE WHEN jsonb_typeof(r #> '{usage,total_tokens}') = 'number' THEN (r #>> '{usage,total_tokens}')::numeric END,
           COALESCE(tok_in, 0) + COALESCE(tok_out, 0)) AS u_total
  FROM traces,
  -- Each response parsed once (OFFSET 0 stops the planner inlining it). jsonb
  -- rejects a \u0000 escape: text with one is used as is if it still parses (a
  -- literal "\\u0000"), else with the escapes stripped, else null.
  LATERAL (SELECT CASE
    WHEN strpos(response_json, '\u0000') = 0 THEN response_json::jsonb
    WHEN pg_input_is_valid(response_json, 'jsonb') THEN response_json::jsonb
    WHEN pg_input_is_valid(replace(response_json, '\u0000', ''), 'jsonb') THEN replace(response_json, '\u0000', '')::jsonb
  END AS r OFFSET 0) parsed
)
SELECT
  CASE WHEN GROUPING(provider, model) = 3 THEN '---' ELSE provider END AS provider,
  CASE WHEN GROUPING(provider, model) = 3 THEN '---' ELSE model END AS model,
  COUNT(*) AS traces,
  ROUND(AVG(latency_ms)::numeric, 0) AS avg_ms,
  SUM(CASE WHEN status_code >= 200 AND status_code < 300 THEN 1 ELSE 0 END) AS ok,
  SUM(CASE WHEN status_code IS NULL OR status_code >= 400 THEN 1 ELSE 0 END) AS errors,
  COALESCE(SUM(u_in), 0) AS tok_in,
  COALESCE(SUM(u_out), 0) AS tok_out,
  COALESCE(SUM(u_total), 0) AS tok_total,
  COALESCE(SUM(u_total), 0) - COALESCE(SUM(u_in), 0) - COALESCE(SUM(u_out), 0) AS tok_think
FROM t
GROUP BY GROUPING SETS ((provider, model), ())
ORDER BY GROUPING(provider, model), traces DESC;
