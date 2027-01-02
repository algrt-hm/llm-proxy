# llm-proxy

llm-proxy is an HTTP-based API built with FastAPI.

It uses uv for package management and to run the service. Ruff is used for formatting and linting.

It detects which of the following API keys are configured:

- PERPLEXITY_API_KEY
- OPENAI_API_KEY
- OPENROUTER_API_KEY
- GEMINI_API_KEY (or GOOGLE_API_KEY)
- CEREBRAS_API_KEY
- DEEPSEEK_API_KEY
- MOONSHOT_API_KEY

and enables the corresponding provider functionality. Anthropic needs no API key: its requests run
through Claude Code on a Claude subscription, with a token saved from the trace viewer
(see [Anthropic via Claude Code](#anthropic-via-claude-code-agent-sdk)).

llm-proxy implements the OpenAI chat and embeddings APIs

(see: https://app.stainless.com/api/spec/documented/openai/openapi.documented.yml)

and uses OpenAI-compatible endpoints. It also provides Ollama and llama.cpp compatibility
endpoints (`/api/tags`, `/api/show`, `/version`, `/props`) so clients like Open WebUI can
discover and use models without extra configuration.

It can also sit in front of non-LLM HTTP APIs: [Brave Search](#brave-search-pass-through)
and [any REST API you name](#generic-rest-pass-through). The proxy holds their keys,
traces every call and, for the generic route, can cache `GET` responses for a set time.

You select the model/provider via the `model` field
(Perplexity, OpenAI, OpenRouter, Google Gemini, Cerebras, Anthropic, DeepSeek, Moonshot AI, or [your own server](#local-models)).

Model selection supports a provider prefix, e.g. `openai/gpt-4o-mini` or
`openrouter/openai/gpt-4o-mini`. The older colon form (`openai:gpt-4o-mini`) still
works but is deprecated and logs a warning.
If no prefix is provided, `LLM_PROXY_DEFAULT_PROVIDER` is used (defaults to `openai`).
If the `model` field is omitted or empty, `LLM_PROXY_DEFAULT_MODEL` is used (defaults to `deepseek/deepseek-v4-pro`).

Each provider except Anthropic and `local` needs an API key. Base URLs have built-in defaults and can be overridden via:
- OPENAI_API_KEY / OPENAI_BASE_URL
- OPENROUTER_API_KEY / OPENROUTER_BASE_URL
- PERPLEXITY_API_KEY / PERPLEXITY_BASE_URL
- GEMINI_API_KEY (or GOOGLE_API_KEY)
- CEREBRAS_API_KEY / CEREBRAS_BASE_URL
- DEEPSEEK_API_KEY / DEEPSEEK_BASE_URL
- MOONSHOT_API_KEY / MOONSHOT_BASE_URL (Kimi, e.g. `moonshot/kimi-k3.1-pro`; see [below](#moonshot-ai-kimi))
- LOCAL_BASE_URL and LOCAL_MODELS, and LOCAL_API_KEY if it wants one (a self-hosted server; see [below](#local-models))
- Anthropic: a Claude Code subscription token, or CLAUDE_CODE_OAUTH_TOKEN as a fallback (see [below](#anthropic-via-claude-code-agent-sdk))

The pass-throughs are not LLM providers and have their own variables (see their sections below):
- BRAVE_API_KEY / BRAVE_API_KEY_2 / BRAVE_KEY_COOLDOWN_S / BRAVE_BASE_URL / BRAVE_TIMEOUT_S / BRAVE_RPS (Brave Search)
- LLM_PROXY_REST_UPSTREAMS plus `<NAME>_BASE_URL` etc. per upstream (generic REST pass-through)

Gemini requests are sent via the official `google-genai` Python SDK rather than OpenAI-compatible HTTP calls.
`GEMINI_BASE_URL` is not used by the SDK path. Anthropic requests run through Claude Code via the
Claude Agent SDK; [see below](#anthropic-via-claude-code-agent-sdk).

Optional auth overrides are available per provider:
- <PROVIDER>_AUTH_HEADER (default: Authorization)
- <PROVIDER>_AUTH_PREFIX (default: Bearer)
- <PROVIDER>_AUTH_QUERY (send API key as a query param instead)

Inbound authentication is not implemented; this is intended for internal use. Accordingly:

> Do not expose this to the internet. Inbound authentication is
> not implemented and the default bind address is `0.0.0.0`. Anyone who can reach
> the server can spend your upstream API credits and read the request/response
> traces stored in the database. Run it only on a trusted network (e.g. `localhost`
> or a private/VPN interface), or place an authenticating reverse proxy in front.

## Getting started

Prerequisites:

- [uv](https://docs.astral.sh/uv/). It installs the pinned Python (3.14.1, see `.python-version`) and the dependencies the first time you run anything, so there is no separate install step.
- An API key for at least one provider.
- Optional: Postgres (SQLite is the default), `psql` or `sqlite3` for the `make stats-*` targets, and Node.js with `npm` for the trace viewer.

Configuration is by environment variables only. The proxy does not read a `.env` file, so export them in your shell (or use the systemd `EnvironmentFile` described below).

```sh
git clone https://github.com/algrt-hm/llm-proxy.git
cd llm-proxy
export OPENAI_API_KEY=sk-...        # any of the provider keys listed above
make run-sqlite                     # port 6969, traces in ./llmproxy.db
```

Then, from another terminal:

```sh
curl http://localhost:6969/health
curl http://localhost:6969/status   # which provider keys were accepted
curl http://localhost:6969/v1/chat/completions \
  -H 'Content-Type: application/json' \
  -d '{"model":"openai/gpt-4o-mini","messages":[{"role":"user","content":"hi"}]}'
```

Interactive API docs are at `http://localhost:6969/docs`. Any OpenAI-compatible client works with `http://localhost:6969/v1` as its base URL and any placeholder API key.

To use Postgres instead, create an empty database (the proxy creates its own tables at startup) and point `LLM_PROXY_DATABASE_URL` at it:

```sh
createdb llm-proxy
export LLM_PROXY_DATABASE_URL=postgresql://postgres@localhost/llm-proxy
make run
```

`make run` sets `LLM_PROXY_RUN_ALT_POSTGRES=1`, which adds a startup check: the database URL must be valid and **every** provider's API key must be set (Anthropic excepted: its token is saved from the trace viewer). With a key missing it asks whether to continue when run in a terminal, and exits when run non-interactively (e.g. under systemd). Use `make run-sqlite`, or leave that variable unset, to start with only some providers configured.

## Runtime environment variables

| Variable | Default | Description |
|----------|---------|-------------|
| `LLM_PROXY_HOST` | `0.0.0.0` | Server bind address |
| `LLM_PROXY_PORT` | `8000` | Server port |
| `LLM_PROXY_RELOAD` | off | Enable dev auto-reload (`1`, `true`, `yes`, `y` or `on`) |
| `LLM_PROXY_LOG_LEVEL` | `INFO` | The proxy's own log level (`DEBUG`, `INFO`, `WARNING`, `ERROR` or `CRITICAL`): which providers and REST upstreams are configured, retries, rate-limit waits. Written to stderr with uvicorn's timestamped format; uvicorn's own lines stay at `INFO` |
| `LLM_PROXY_DEFAULT_PROVIDER` | `openai` | Provider used when model has no prefix |
| `LLM_PROXY_DEFAULT_MODEL` | `deepseek/deepseek-v4-pro` | Model (with optional provider prefix) used when `model` field is omitted or empty |
| `OPENAI_PROMPT_CACHE_MODE` | — | `explicit` or `implicit`: added as `prompt_cache_options.mode` to OpenAI chat requests for GPT-5.6 and later that don't set it (older models reject the field). OpenAI's default, `implicit`, writes every prompt of 1,024+ tokens to its cache at 1.25× the input rate; `explicit` writes only up to breakpoints the client marks, so a client that marks none pays no cache-write charge. Set `explicit` when traffic rarely repeats a long prompt within 30 minutes. Unset: requests go as sent. |
| `LLM_PROXY_TIMEOUT_S` | `900` | HTTP request timeout (seconds); also the longest a Claude Code run may take |
| `LLM_PROXY_DB_URL` | `sqlite+aiosqlite:///./llmproxy.db` | SQLAlchemy database URL (SQLite 3.35+ and Postgres supported, e.g. `postgresql+asyncpg://user:pass@localhost/llmproxy`) |
| `LLM_PROXY_RUN_ALT_POSTGRES` | off | Run the strict startup check (valid `LLM_PROXY_DB_URL` and every provider key set; see Getting started). Set by `make run` |
| `LLM_PROXY_MAX_RETRIES` | `2` | Max retry attempts on transient upstream errors (429, 502, 503, 504) |
| `LLM_PROXY_RETRY_BASE_DELAY_S` | `1.0` | Base backoff delay (seconds); baseline delay is `base * 2^attempt` (capped at 30s inside shared retry helper) |
| `LLM_PROXY_MODELS_CACHE` | `./llmproxy_models.json` | Path to cached model lists (refreshed automatically after 24h in the background, or immediately via `GET /v1/models?refresh=true`) |
| `CLAUDE_CODE_OAUTH_TOKEN` | — | Claude subscription token (from `claude setup-token`) for `anthropic/` requests, used only when none is saved on the viewer's Claude Code page |
| `CLAUDE_CODE_MAX_CONCURRENCY` | `2` | Most Claude Code processes running at once; further `anthropic/` requests wait |
| `CLAUDE_CODE_CONFIG_DIR` | `~/.local/state/llmproxy/claude` | Claude Code's configuration directory (its `CLAUDE_CONFIG_DIR`), kept apart from `~/.claude`; the CLI runs in its `cwd` subdirectory, which should not be inside a git repository |
| `CLAUDE_CODE_CONTEXT_NOTE` | a built-in note | Text added at the end of every `anthropic/` system prompt to tell the model it has no tools and that the CLI's environment reminder describes the server. Empty sends none |
| `CLAUDE_CODE_CLI_PATH` | bundled | A `claude` binary to run instead of the one bundled with the SDK. It must be 2.1.248 or later: older versions ignore the verbatim-prompt flag, so message text could trigger slash commands or `@path` file reads |
| `LLM_PROXY_DATABASE_URL` | — | Postgres connection string used by the web frontend and `make run`/`make stats-postgres` (plain `postgresql://`, e.g. `postgresql://postgres@myhost/llm-proxy`) |

## Anthropic via Claude Code (Agent SDK)

`anthropic/<model>` chat requests don't go to the Anthropic API with an API key. Each one runs Claude Code through the [Claude Agent SDK](https://code.claude.com/docs/en/agent-sdk/overview) (`claude-agent-sdk`) and is billed to a Claude subscription instead of API credits. A request is the equivalent of:

```bash
claude -p "<prompt>" --model <model> --system-prompt "<system, or empty>" --tools "" --max-turns 1
```

The SDK's wheel bundles the Claude Code CLI (about 150 MB to download, 320 MB installed), so nothing else needs installing. `CLAUDE_CODE_CLI_PATH` points the proxy at another `claude` binary instead.

### Authentication

The CLI authenticates with a subscription token from `claude setup-token`:

1. On a computer with a browser, run `claude setup-token`. It needs a Claude Pro or Max plan. Approve access in the browser; the token (`sk-ant-oat01-…`) prints in the terminal and lasts one year.
2. Open the trace viewer's **Claude Code** page (`/claude-code`) and paste it. The token is stored in the `settings` table and the proxy re-reads it every 15 seconds, so no restart is needed. The page shows only the token's last four characters, and it refuses API keys.

`CLAUDE_CODE_OAUTH_TOKEN` in the proxy's environment is a fallback for when no token is saved, for example under `make run-sqlite`, whose database the viewer can't reach. With neither, `anthropic/` requests answer `503`.

The CLI would use an API key in preference to the subscription, so the proxy hands it `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN` and, when set, `ANTHROPIC_BASE_URL` as empty values. `ANTHROPIC_API_KEY` is no longer used for anything and can be removed from the environment.

Like the proxy, the viewer has no login: anyone who can reach it can replace the token, though not read it.

### What a request becomes

- **System prompt:** `system` and `developer` messages become `--system-prompt`, followed by a short note (below). Claude Code's own system prompt is never used.
- **What the CLI adds:** every request also carries, from the CLI itself, the line "You are a Claude agent, built on Anthropic's Claude Agent SDK." ahead of the system prompt. Reminders in front of the user's message give the model id and today's date, and describe the CLI's environment: its working directory, whether that is a git repository, the platform, shell and OS version, and notes on handling downloaded files. No setting turns the environment reminder off; bare mode does, but it refuses subscription tokens. Left alone, models read it as having tools ("I can run bash commands and work with files"). So the proxy ends every system prompt with a note saying the model has no tools and that the environment belongs to the relaying server, not the user's machine. Set `CLAUDE_CODE_CONTEXT_NOTE` to replace the note, or to an empty value to send none. With the note, models stop claiming tools, but asked directly where they run, some (Sonnet 5 in testing) still describe the server's OS and folder. The note is the same for every request (`CLAUDE_CODE_CONTEXT_NOTE` applies to the whole process), so a client prompt that asks the model to play a shell or tool environment may get pushback from it. The response cache keys on the client's request, not on what is sent to Claude Code, so changing or disabling the note doesn't invalidate cached answers: send `"cache": false` to refresh one.
- **Conversation:** the last message must be a user message, and it becomes the prompt. The CLI can't be handed a prior conversation, so earlier turns are flattened into a transcript in front of it (`[user]`, `[assistant]` and `[tool result]` blocks). Only text is sent; images and other parts are skipped with a warning.
- **Isolation:** no built-in tools, one turn, no settings, hooks or `CLAUDE.md` from `~/.claude`, and no session transcripts. Message text is delivered verbatim, with no slash commands and no `@path` file mentions, so a chat message can't make the CLI read a file on the proxy host.
- **Refused with `400`:** `tools`, `functions` and `n > 1`. Claude Code runs its own tool loop and can't hand tool calls back to the client.
- **Ignored:** `temperature`, `top_p`, `stop`, `seed` and the penalties. The CLI has no options for them.
- **Reasoning:** `reasoning_effort` (`minimal` counts as `low`, then `low` to `max`) or `reasoning.effort` sets `--effort`. `reasoning: {enabled: false}` turns thinking off, `{enabled: true, budget: N}` (or `max_tokens: N`) sets a thinking budget, and `{enabled: true}` asks for adaptive thinking, the same convention as the Gemini adapter. A model that doesn't take a setting answers `400`; Fable's thinking can't be switched off, for instance.
- **Structured output:** `response_format` `json_schema` becomes `--json-schema`, and the message content is the JSON. `json_object` is structured output that accepts any object.
- **Output limit:** `max_tokens` or `max_completion_tokens` becomes `CLAUDE_CODE_MAX_OUTPUT_TOKENS`. An answer that reaches it comes back with `finish_reason: "length"`. Claude Code continues a few times before stopping, so that text can be longer than the limit.
- **Models:** any id Claude Code accepts, either a full id (`claude-fable-5-1`, `claude-opus-5`, `claude-haiku-4-5-20251001`) or an alias (`opus`, `sonnet`, `haiku`, `fable`, `opus[1m]`). `/v1/models/anthropic` lists models.dev's Anthropic models followed by the aliases (with the model each one runs in `resolves_to`), with no API key needed.

### Responses

Responses are OpenAI chat completions:

- `model` is the model that answered, so an alias comes back resolved (`haiku` → `claude-haiku-5-5`).
- `usage.prompt_tokens` includes cache reads and writes, which are split out in `prompt_tokens_details.cached_tokens` and `cache_write_tokens`.
- Thinking tokens are in `completion_tokens_details.reasoning_tokens` and in `total_tokens`, but not in `completion_tokens`, so the viewer's Tok Think column shows them.
- A top-level `claude_code` object carries the CLI's session id, `total_cost_usd` (the call's price at API rates), durations, the CLI version, `api_key_source` (`none` when the subscription token was used) and `effort`, the effort passed to the CLI (so `low` for a request that asked for `minimal` or `none`; absent when the request set none).

The viewer's Est. Cost for anthropic is therefore the models.dev API price: what the subscription saved, not what was charged.

Streaming (`stream: true`) sends text deltas as they arrive, thinking as `reasoning_content` deltas when the model shows any, and a final usage chunk when `stream_options.include_usage` is set. The proxy waits for the first text before answering, so a failure that comes first (a refused token, a usage limit, an unknown model) still gets a proper status code and can be retried. A failure after text has gone out ends the stream with an `error` event.

### Limits, errors and retries

| Condition | Response |
|---|---|
| No token saved | `503` |
| Token refused (expired or revoked) | `502`, pointing at the Claude Code page |
| Subscription usage limit reached | `429` with `Retry-After`: seconds until the window resets |
| Unknown model, invalid request | The API's status (`404`, `400`) and message |
| API overloaded or server error, CLI crash | `502`, after retries |
| No result within `LLM_PROXY_TIMEOUT_S` | `504` |

Server errors and crashes are retried like the HTTP providers' (`LLM_PROXY_MAX_RETRIES`, exponential backoff). A usage limit is retried only when its window resets within a minute. There is no client-side rate limiter for anthropic. Anthropic enforces the subscription's 5-hour and 7-day windows itself, and the latest utilisation the CLI reported is shown on the Claude Code page and in `/status`.

Each request is a CLI process of a few hundred MB, so at most `CLAUDE_CODE_MAX_CONCURRENCY` (default 2) run at once and the rest wait their turn. The CLI keeps its configuration in `CLAUDE_CODE_CONFIG_DIR` (default `~/.local/state/llmproxy/claude`), apart from `~/.claude`, and runs in its `cwd` subdirectory. That directory is outside the checkout on purpose: the CLI tells the model whether its working directory is a git repository. A `llmproxy_claude` directory left in the checkout by an earlier version can be deleted.

`GET /status` reports `providers.anthropic` from the token, checked on every call, and a `claude_code` block:

```json
"claude_code": {
  "token": {"saved": true, "source": "db", "masked": "sk-ant-oat01-…wxyz", "saved_at": "2026-12-13T12:46:43+00:00"},
  "cli_version": "2.1.346", "cli_path": "bundled", "config_dir": "/home/mike/.local/state/llmproxy/claude",
  "max_concurrency": 2, "in_flight": 0, "waiting": 0, "api_key_source": "none",
  "last_request": {"at": "…", "request_id": "…", "model": "claude-fable-5-1", "ok": true, "http_status": 200, "error": null},
  "last_success_at": "…",
  "rate_limit": {"status": "allowed", "type": "five_hour", "windows": {"five_hour": {"status": "allowed", "utilization": 0.05, "resets_at": "…"}}}
}
```

Startup validation only checks that a token is there, because probing it would spend subscription usage on every restart. The last request's outcome shows whether it works.

### Live usage from Claude Code's `statusLine`

Because the proxy only sees subscription usage when an `anthropic/` request runs through it, `POST /claude-code/statusline` accepts Claude Code's `statusLine` JSON payload (up to 64 KiB, extracting `rate_limits`, optional `host`, `version`, `model`, and hourly non-cached `token_buckets`), stores rate limits in `settings['claude_code.statusline']` and hourly token totals in `claude_code_token_usage`, and exposes rate limits in `/status` under `claude_code.statusline`. Within a window, stale readings (an earlier `resets_at`, or lower utilisation for the same `resets_at`, e.g. from an idle Claude Code session) are ignored (`{"recorded": false, "reason": "stale"}`), prior top-level metadata (`host`, `claude_code_version`, `model`) is carried forward when omitted, and windows more than 8 days past their reset (or last-seen) time are pruned on update and startup. Token buckets are keyed by `(host, session_id, bucket_start)` with monotonic `GREATEST`/`MAX` upserts so retries and backfills are idempotent; rate-limit and token-bucket writes are handled independently, so if rate limits succeed while token-bucket persistence fails the response is `200` with `"buckets_error": true` (and `503` if nothing was saved).

The `/claude-code` page merges both sources field by field per window (preserving proxy `rejected`/`allowed_warning` states alongside fresher statusline percentages, and always showing an active top-level proxy rejection), shows a pro-rata pace bar with remaining daily/hourly quota budget, and shows today's average non-cached `tok/min` (over local wall-clock minutes since midnight) with the implied token intensity needed to reach 100% by reset and even weekly pace.

`scripts/claude_statusline.py` is a stdlib-only wrapper (compatible with Python 3.9+ so it runs under `/usr/bin/python3` on hosts without 3.14) that you can wire into `~/.claude/settings.json` (wrapping an existing statusline tool after `--`, or standalone):

```json
"statusLine": {
  "type": "command",
  "command": "/path/to/llm-proxy/scripts/claude_statusline.py -- /path/to/claude-monitor --statusline"
}
```

It reads `LLM_PROXY_BASE_URL` or `LLM_PROXY_URL` (stripping a trailing `/v1`), throttles per `session_id` (enforcing a 15 s retry cooldown on every attempt, sending changed `rate_limits` immediately after the cooldown, and pacing transcript-only updates and heartbeats to at most once per 60 s while pruning session entries older than 24 h), guards against leaked epoch percentages, parses the session's local JSONL transcript (plus sibling `subagents/*.jsonl`, deduplicating streaming `message.id` lines pinned to their earliest timestamp and counting non-cached `input + cache_write + output` tokens) in the detached background sender so the status bar never stalls, and supports `--backfill` (chunked at 150 buckets per POST, ordered oldest-session first with cross-session `message.id` dedup) to idempotently import the last 8 days from `~/.claude/projects/`.

## Moonshot AI (Kimi)

`moonshot/<model>` goes to Moonshot's official API (`https://api.moonshot.ai/v1`) with
`MOONSHOT_API_KEY`, e.g. `moonshot/kimi-k3.1-pro`. `/v1/models/moonshot` lists what the key can use.
Requests are passed through unchanged, so Moonshot's own rules for `kimi-k3.1-pro` apply:

- **Reasoning defaults to `max`.** Set it with `reasoning_effort`: `low`, `high` or `max`, so send
  `low` for quick or cheap requests. Moonshot documents reasoning as always on, but `none` was
  accepted and turned it off when tried on 23 Dec 2026. `thinking` is not supported.
- **Leave out the sampling parameters.** `temperature` (1.0), `top_p` (0.95), `n` (1) and the
  penalties (0) are fixed, and Moonshot documents any other value as an error.
- **Reasoning counts towards the output limit and the bill.** A small `max_completion_tokens` can be
  used up before there is any answer.
- **Multi-turn and tool calls:** send the assistant message back whole, `reasoning_content` included.
- There is no documented embeddings endpoint.

Keys from `platform.kimi.ai` (used here) and `platform.kimi.com` (China) are not interchangeable; for
the latter, set `MOONSHOT_BASE_URL=https://api.moonshot.cn/v1`.

## Local models

`local/<model>` goes to a self-hosted OpenAI-compatible server, such as llama-swap, vLLM or llama.cpp:

```bash
LOCAL_BASE_URL=http://gpu-box:8080/v1
LOCAL_MODELS=glm-5.3-flash,kev-4b,qwen3-embed-4b
```

- **Only the models in `LOCAL_MODELS`** (comma-separated, exact names) can be requested or are listed; any other gets a 404 without reaching the server. This is because llama-swap loads a model when it is first requested, and may unload another to make room.
- **No key needed.** Set `LOCAL_API_KEY` (and `LOCAL_AUTH_HEADER` etc.) only if the server asks for one. Without both variables above, `local/` requests get a 503.
- **Chat and embeddings** are passed through unchanged, so streaming, tools and `reasoning_effort` work if the server supports them.
- **Aliases:** llama-swap's work too, listed with the model they stand for in `resolves_to` (`local/glm-5.3-flash` → `local/llm_glm-5.3-flash-pp`). That model needs its own entry in `LOCAL_MODELS` to be requested by its full name.
- **Embedding models** such as `qwen3-embed-4b` answer on `POST /v1/embeddings`, and are cached like any other embeddings.
- **Decision models** such as `kev-4b` answer on `POST /v1/systemone` instead of chat (see below).
- The trace viewer shows its cost as $0.

After changing either, restart the proxy and call `/v1/models?refresh=true` once, as the model list may be cached.

### Decision models (`/v1/systemone`)

[Kev-4B](https://huggingface.co/jaredpalmer/kev-4b) reads a document (`state`) and answers typed questions about it with probabilities, without generating text. Use it to classify, route or check things where you want to act on the confidence:

```bash
curl http://localhost:6969/v1/systemone -H 'Content-Type: application/json' -d '{
  "model": "local/kev-4b",
  "state": "I was charged twice for order 1182. Please refund one of the charges.",
  "questions": {
    "team": {"type": "choice", "instructions": "Which team should handle this?",
             "criteria": {"billing": "Charges and refunds", "shipping": "Deliveries", "returns": "Exchanges"}},
    "urgent": {"type": "noul", "instructions": "Does this need a reply today?"}
  }
}'
```

```json
{"answers": {"team": {"type": "choice", "choice": "billing", "probabilities": {"billing": 0.95, "shipping": 0.02, "returns": 0.03}, "confidence": 0.92},
             "urgent": {"type": "noul", "noul": 0.75}},
 "usage": {"input_tokens": 82, "output_tokens": 0}}
```

- **Question types:** `choice` (named options), `score` (`criteria` is a list of levels, lowest first) and `noul` (the probability of yes).
- The request and response are passed through unchanged, in the format of TypeSafe's System One API as [llama-server implements it](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md).
- Only `local/` models in `LOCAL_MODELS` are served; any other provider gets a 400.
- `output_tokens` is always 0, so the trace viewer shows "—" under Tok Out.
- Answers are cached like chat responses (`cache: false` to bypass). There is no streaming, and `Idempotency-Key` is ignored.

## Provider balances

`GET /balances` returns the prepaid credit left with the providers that report it: OpenRouter (`/credits`), DeepSeek (`/user/balance`) and Moonshot (`/users/me/balance`). OpenAI and Cerebras have no balance endpoint.

```json
{
  "checked_at": "2026-12-31T12:12:13Z",
  "providers": [
    {"provider": "openrouter", "balances": [{"currency": "USD", "available": 12.5, "breakdown": {"purchased": 20.0, "used": 7.5}}], "error": null},
    {"provider": "deepseek", "balances": [], "error": "no API key configured"}
  ]
}
```

- It uses each provider's normal `<PROVIDER>_API_KEY` and base URL. An OpenRouter organization account needs a management key, or one created by an admin.
- The providers are asked at the same time on every call (nothing is cached), with 10 seconds each. One that fails has its reason in `error` and doesn't affect the others.
- `balances` has one entry per currency: DeepSeek can hold both USD and CNY. Moonshot's reply names no currency, so it follows the base URL: CNY for `api.moonshot.cn`, otherwise USD.

## Brave Search pass-through

`GET` and `POST /brave/res/v1/{path}` forward to the [Brave Search API](https://api-dashboard.search.brave.com/api-reference)
(`https://api.search.brave.com/res/v1/{path}`, override with `BRAVE_BASE_URL`),
adding `X-Subscription-Token` from `BRAVE_API_KEY` (or its fallback, below). It mirrors Brave's own URL
layout, so a client changes only its base URL to `http://<proxy>/brave/res/v1`
and sends no key. Every path, query parameter and POST body is passed through unchanged, e.g.:

```sh
curl "http://localhost:6969/brave/res/v1/llm/context?q=how+deep+is+the+mediterranean"
```

- Brave is not an LLM provider, so it is not in the provider list, not
  validated at startup, and not required by the missing-key preflight.
  `GET /status` reports `"brave": {"configured": true|false, "keys": N,
  "cooldown": [...]}`, the last naming the keys currently being skipped (below).
- `BRAVE_API_KEY_2` is an optional fallback key, normally on a second Brave
  subscription. `BRAVE_API_KEY` is preferred; if Brave refuses it with `401`,
  `402`, `403` or `429` (bad key, credits or quota spent, rate limited), the
  same request goes straight to the second key without retrying the first.
  Other errors (`5xx`, connection failures) are retried on the same key. A
  request sent with the second key has `"key": "BRAVE_API_KEY_2"` in its trace
  payload.
- A refused key is then skipped for `BRAVE_KEY_COOLDOWN_S` seconds (default
  `300`; `0` disables the skip) rather than costing every search a wasted round
  trip and a warning for as long as it stays dead, and is tried again after
  that, so a key that comes back (credits added, the month's quota reset) is
  picked up within that time. A `429` for the per-second window alone (Brave's
  `X-RateLimit-Remaining` shows the month's quota unspent) skips the key only
  until that window resets. When every key is cooling down they are all tried.
  A trace whose request passed over a key lists it under `"skipped"`.
- Without either key, the route returns `503`. A path that isn't a plain
  lowercase `a/b` path of at most 128 characters (e.g. one containing `..`) returns
  `400` and is never forwarded; it is traced with model `invalid-path`.
- Only `Accept`, `Api-Version`, `Cache-Control`, `Content-Type`, `User-Agent` and
  `X-Loc-*` request headers are forwarded. A client-supplied `X-Subscription-Token`
  (header or query param) is dropped. Brave's `X-RateLimit-*` and `Retry-After`
  response headers are passed back. The response body and content type are
  returned exactly as Brave sent them; streamed responses are buffered and
  delivered in one piece.
- Each call is recorded in `traces` with provider `brave` and model set to the
  endpoint path (`llm/context`); the request payload is `{"path", "params"}`
  (plus `"method"` and `"body"` for POST, and `"key"` / `"skipped"` naming the
  key variables used or passed over) and never contains a key.
- Each upstream attempt times out after `BRAVE_TIMEOUT_S` seconds (default 30),
  not the proxy-wide `LLM_PROXY_TIMEOUT_S`.
- Retries follow the same rules as the LLM providers (below). Calls are also
  paced at `BRAVE_RPS` per second (default 1, the free plan; `0` disables
  pacing), shared by both keys. Brave's limits are per subscription and shared
  by every key on it, so one pacer is exact when both keys are on one
  subscription and merely cautious when they are not (with failover, nearly all
  traffic goes through one key at a time anyway); set `BRAVE_RPS` to the slower
  plan's rate. A `429` holds queued searches until Brave's window resets
  (`Retry-After`, else the per-second part of `X-RateLimit-Reset`).
- Responses are **never** served from the response cache: that cache has no TTL,
  and search results should change over time.

## Generic REST pass-through

Any other HTTP API can be put behind the proxy without code changes, to get the
same key handling, tracing, retries and pacing, plus an optional TTL cache.
List the upstreams in `LLM_PROXY_REST_UPSTREAMS` (comma-separated) and give each
a base URL; `/rest/<name>/<path>` then forwards to `<NAME>_BASE_URL/<path>` with
the query string and body unchanged. `GET`, `POST`, `PUT`, `PATCH` and `DELETE`
are accepted.

For example, the [TfL API](https://api.tfl.gov.uk), which takes its key as the
`app_key` query parameter:

```sh
LLM_PROXY_REST_UPSTREAMS=tfl
TFL_BASE_URL=https://api.tfl.gov.uk
TFL_API_KEY=...
TFL_AUTH_QUERY=app_key
TFL_CACHE_TTL_S=60
```

```sh
curl "http://localhost:6969/rest/tfl/Line/Mode/tube/Status"
```

Or a public API with no key whose terms want callers identified and paced,
such as [Nominatim](https://operations.osmfoundation.org/policies/nominatim/)
(one request a second, an identifying `User-Agent`, results cached):

```sh
LLM_PROXY_REST_UPSTREAMS=tfl,nominatim
NOMINATIM_BASE_URL=https://nominatim.openstreetmap.org
NOMINATIM_RPS=1
NOMINATIM_CACHE_TTL_S=2592000
NOMINATIM_USER_AGENT="llm-proxy/1.0 (+https://github.com/algrt-hm/llm-proxy)"
```

Per-upstream settings (`<NAME>` is the upper-cased name):

| Variable | Default | Meaning |
|---|---|---|
| `<NAME>_BASE_URL` | required | Where `/rest/<name>/` points. |
| `<NAME>_API_KEY` | none | Credential the proxy adds. Omit for a public API. |
| `<NAME>_AUTH_HEADER` / `<NAME>_AUTH_PREFIX` | `Authorization` / `Bearer` | Header the key is sent in (set the prefix to empty for a bare key). |
| `<NAME>_AUTH_QUERY` | none | Send the key as this query parameter instead of a header. |
| `<NAME>_CACHE_TTL_S` | `0` (off) | Serve a repeated `GET` from the trace DB for this many seconds. |
| `<NAME>_RPS` | `0` (unpaced) | Maximum upstream calls per second. |
| `<NAME>_TIMEOUT_S` | `30` | Timeout per upstream attempt. |
| `<NAME>_FORWARD_HEADERS` | none | Extra request headers to forward (comma-separated), e.g. an API-version header. |
| `<NAME>_USER_AGENT` | none | The `User-Agent` the upstream sees, in place of whatever the client sent (or did not send: httpx's stock agent goes otherwise, which Nominatim refuses with 403). Latin-1 text with no control characters. Unset: the client's is forwarded. |

- A name is lowercase `[a-z][a-z0-9_]{0,31}` and cannot be an LLM provider's or
  `brave`. `GET /status` lists each upstream under `"rest"` with its base URL,
  whether it has a key (`auth`, never the key itself), `cache_ttl_s`, `rps` and
  `user_agent`, and says why a misconfigured one is refused; a request to one
  returns `503`, and to an unlisted name `404`.
- Clients send no credentials. Only `Accept`, `Accept-Language`, `Content-Type`,
  `User-Agent` and the `<NAME>_FORWARD_HEADERS` are forwarded; `Authorization`,
  `Cookie` and the upstream's own key header or query parameter are always
  dropped from the client's request. With `<NAME>_USER_AGENT` set, the client's
  `User-Agent` is replaced by it: the proxy is the application the upstream
  deals with, so it identifies itself once, however each client does.
- A path with a `.` or `..` segment returns `400` and is never forwarded. The
  path is decoded and re-encoded on the way through, so an encoded slash (`%2F`)
  inside a segment reaches the upstream as a plain `/`.
- The response status, body and content type are returned as the upstream sent
  them, with its headers except hop-by-hop ones, `Set-Cookie` and `X-Cache`.
  Redirects are returned, not followed.
- Each call is recorded in `traces` with provider = the upstream name and model
  = the path (cut to 256 characters); the request payload is
  `{"method", "path", "params"}` plus `"headers"` and `"body"` when present,
  and never contains the key. Requests to an unlisted or misconfigured
  upstream are not traced.
- **Caching** applies to `GET` responses with a 2xx status, keyed on path, query
  and forwarded headers (except `User-Agent`, `If-None-Match` and
  `If-Modified-Since`: a client that sends the tag of its last answer each time,
  as mxa's weather tool does, would otherwise never hit). When an upstream
  caches, those two headers are not sent to it either, so a miss always fetches
  a full answer the cache can keep; forwarded, the upstream would answer `304`,
  which can't be cached, and once the cached copy expired every request would
  go upstream until the resource changed. A cached `200` is a valid answer to a
  conditional request. Without a cache they are forwarded as configured. A hit returns `x-cache: hit`, an
  `Age` header and the original `x-request-id`, and is logged in `cache_hits`;
  a cacheable miss returns `x-cache: miss`. Send `Cache-Control: no-cache` to
  skip the lookup; the fresh answer then replaces the cached one. JSON is
  served re-serialised as `application/json`, other UTF-8 text byte-for-byte
  with its content type; binary and empty responses are not cached. A hit
  carries none of the upstream's other headers.
- Retries follow the rules below for `GET`, `PUT` and `DELETE`. `POST` and
  `PATCH` are retried only after a `429`, since repeating one after a dropped
  connection or a `5xx` could do the work twice. A `429` also holds queued
  calls to that upstream until its `Retry-After` has passed.

## Retries

- Retryable upstream conditions: HTTP status `429/502/503/504` and connection errors. Timeout exceptions are **not retried** (fails immediately with 504).
- Default retry count: `LLM_PROXY_MAX_RETRIES=2` (up to 3 total attempts).
- Baseline delay is exponential backoff: `LLM_PROXY_RETRY_BASE_DELAY_S * 2^attempt`.
- HTTP providers: when upstream sends a `Retry-After` header it is respected as-is (plus jitter, uncapped — the server knows its own rate-limit window); otherwise exponential backoff with jitter is used.
- Gemini SDK (non-streaming chat + embeddings): retries are exception-driven and now parse retry hints from SDK error text (for example `Please retry in 53s` or `retryDelay: '53s'`). When present, the proxy waits at least that hinted duration before retrying.
- Gemini streaming requests are not retried.
- Anthropic (Claude Code): failed runs are retried on server errors, overload and CLI crashes, and on a usage limit only when it resets within a minute; see [Limits, errors and retries](#limits-errors-and-retries).

## Response caching

- Non-streaming `POST /v1/chat/completions`, `POST /v1/embeddings` and `POST /v1/systemone` requests are cached by `(provider, model, request payload)` using the `traces` table.
- Embeddings are always eligible for caching (never streaming) and benefit especially since they are deterministic.
- Cache lookups are enabled by default.
- Disable cache lookup for a specific request with `cache: false` in the request body.
- Invalid `cache` values return `400` (expected boolean-like value).
- Streaming responses are not served from cache (the `stream` flag is part of the cache key, so streaming and non-streaming requests never collide).
- Degenerate chat completions (every choice has null or empty content and no tool calls) are not served from cache, preventing cache poisoning from flaky provider responses. A tool-calling turn (empty content, `tool_calls` beside it) is a real answer and is served, so an agent's repeated run replays turn by turn.
- Cache hits (both response and idempotency) are logged to a `cache_hits` table for observability.
- There is deliberately no TTL: identical requests are served from cache indefinitely (use `cache: false` to bypass).

## Idempotency

- Send an `Idempotency-Key` header (max 256 chars) on `POST /v1/chat/completions` (non-streaming) or `POST /v1/embeddings` for retry safety: repeating a request with the same key returns the stored response (`x-idempotency: cached` header) instead of hitting the provider again.
- Keys are scoped to `(key, provider, model)`, and only successful (2xx) responses are replayed.
- Reusing a key with a **different request payload** returns `409 Conflict` (Stripe-style) rather than silently serving the previous response. The check compares the request fingerprint (`cache_key`) stored on the trace; traces recorded before fingerprints existed are served without the check.

## Streaming

- Streaming chat completions (`stream: true`) are proxied through as raw SSE from upstream to the client with no transformation overhead.
- As chunks pass through, the proxy incrementally parses SSE data lines to extract the assistant text and usage metadata — no buffering of the full raw response in memory.
- After the stream completes, a structured `chat.completion` trace (same shape as non-streaming responses, including token usage) is recorded to the database.
- Gemini streaming uses the Google GenAI SDK and builds OpenAI-compatible SSE chunks on the fly.
- Anthropic streaming builds OpenAI-compatible SSE chunks from Claude Code's stream events, and waits for the first text before answering so an early failure keeps its status code.
- Trace writes are shielded from client disconnects via `asyncio.shield`, so a client dropping mid-stream does not lose the trace.

## Formatting, linting and tests

- `make format` (runs `uv run ruff check --fix .` then `uv run ruff format .`)
- `make lint` (runs `uv run ruff check .` without applying fixes)
- `make test` (runs `uv run pytest tests/`)

## Running locally

- `make run` (port `6969`, Postgres DB via `LLM_PROXY_DATABASE_URL`, runs at low CPU priority via `nice -n20`)
- `make run-sqlite` (port `6969`, SQLite DB, runs at low CPU priority via `nice -n20`)
- `uv run python main.py --require-db-url` (fail fast if `LLM_PROXY_DB_URL` is unset)

The server binds to `0.0.0.0` by default, so it is accessible to other machines on the LAN.
For OpenAI-compatible clients on the same network, use `http://<LAN_IP>:6969/v1` as the base URL (no API key required).
Clients that probe for Ollama or llama.cpp endpoints (e.g. Open WebUI) will also work — the proxy responds to `/api/tags`, `/api/show`, `/api/v1/models`, `/version`, and `/props`.

Model lists are fetched at startup and cached to `LLM_PROXY_MODELS_CACHE`. The running process re-fetches them in the background once the cache is 24 h old without blocking discovery endpoints, and `GET /v1/models?refresh=true` (also `/api/v1/models`, or `/v1/models/{provider}?refresh=true` to refresh only that provider) forces an immediate re-fetch with concurrent refreshes coalesced. If a provider returns an empty list on a refresh, its previous list is kept.

- **Aliases** have a `resolves_to` field with the model they currently run: `openrouter/~z-ai/glm-latest` → `openrouter/z-ai/glm-5.4`, `anthropic/opus` → `anthropic/claude-opus-5-5`. OpenRouter's come from its model list, and Claude Code's from the installed CLI (asked without sending a prompt). Both are as of the last fetch.
- **OpenRouter duplicates are left out** of `/v1/models`, `/api/v1/models` and `/api/tags`: an OpenRouter model is hidden when its maker's own API (OpenAI, Anthropic, DeepSeek, Moonshot, Gemini, Perplexity) is configured here and lists the same model. An alias counts as the model it resolves to, and a variant (`:batch`, `:tee`) or dated snapshot as its base model. Models the maker's API doesn't list stay (e.g. `openrouter/moonshotai/kimi-k2.6`). `/v1/models/openrouter` lists everything, and hidden models can still be requested, for example to use tools with a Claude model, which `anthropic/` doesn't support.

## Running as a systemd service

The proxy runs as a systemd **user** service (no root required), configured for the Postgres backend on port `6969`:

- Unit file: `~/.config/systemd/user/llm-proxy.service`
- Environment file: `~/.config/llm-proxy/env` (mode `600`; provider API keys plus `LLM_PROXY_DB_URL`, `LLM_PROXY_PORT`, `LLM_PROXY_RUN_ALT_POSTGRES`, and, for the pass-throughs, `BRAVE_API_KEY` (and optionally `BRAVE_API_KEY_2` and `BRAVE_RPS`) and `LLM_PROXY_REST_UPSTREAMS` with each upstream's `<NAME>_*` settings; restart the service after editing it)
- Lingering is enabled (`loginctl enable-linger`), so the service starts at boot without a login

The unit file (adjust the two absolute paths to your checkout and your `uv`):

```ini
[Unit]
Description=LLM proxy (FastAPI on port 6969, Postgres backend)
After=network-online.target
StartLimitIntervalSec=0

[Service]
WorkingDirectory=/home/mike/repos/llm-proxy
EnvironmentFile=%h/.config/llm-proxy/env
ExecStart=/home/mike/.local/bin/uv run python main.py
Nice=19
Restart=always
RestartSec=5

[Install]
WantedBy=default.target
```

The environment file is plain `KEY=value` lines, for example:

```sh
LLM_PROXY_PORT=6969
LLM_PROXY_DB_URL=postgresql+asyncpg://postgres@dbhost/llm-proxy
OPENAI_API_KEY=sk-...
BRAVE_API_KEY=...
BRAVE_API_KEY_2=...
BRAVE_RPS=50
LLM_PROXY_REST_UPSTREAMS=tfl
TFL_BASE_URL=https://api.tfl.gov.uk
TFL_API_KEY=...
TFL_AUTH_QUERY=app_key
TFL_CACHE_TTL_S=60
```

Note that the service reads `LLM_PROXY_DB_URL` directly (SQLAlchemy form, `postgresql+asyncpg://`); only `make run` derives it from `LLM_PROXY_DATABASE_URL`.

First-time install:

```bash
mkdir -p ~/.config/systemd/user ~/.config/llm-proxy
# write the unit file and the env file shown above, then:
chmod 600 ~/.config/llm-proxy/env
loginctl enable-linger "$USER"
systemctl --user daemon-reload
systemctl --user enable --now llm-proxy
```

To deploy a new version: `git pull` in the checkout, then `systemctl --user restart llm-proxy`. When the pull changes dependencies, run `uv sync` first, so the service doesn't download them while starting (`claude-agent-sdk` alone is about 150 MB). `make deploy` does all of this and then redeploys the trace viewer (see [Running it under pm2](#running-it-under-pm2)): pull (fast-forward only), `uv sync`, restart the service and wait for it to answer `/health` (it stops here if that takes more than about 5 minutes), then `npm ci && npm run build` in `web/`, both under `nice -n19` so they don't starve the proxy, and `pm2 restart llm-proxy-web`. Run it in a login shell with `LLM_PROXY_DATABASE_URL` exported; it stops at the first failing step, so a failed web build leaves the old viewer running.

Useful commands:

```bash
systemctl --user status llm-proxy     # check state
systemctl --user restart llm-proxy    # restart (e.g. after a code change or key rotation)
systemctl --user stop llm-proxy       # stop
systemctl --user start llm-proxy      # start
journalctl --user -u llm-proxy -f     # follow logs (replaces llm-proxy-alt.log)
journalctl --user -u llm-proxy -n 100 # last 100 log lines
```

The journal carries the proxy's own lines (database check, which providers and
REST upstreams are configured, retries, rate-limit waits) at `LLM_PROXY_LOG_LEVEL`,
default `INFO`, in the same timestamped format as uvicorn's.

After editing the unit file, run `systemctl --user daemon-reload` before restarting.
After rotating an API key, edit `~/.config/llm-proxy/env` and restart the service.

Note: when the service is running it holds port `6969`, so stop it first (`systemctl --user stop llm-proxy`) before starting a foreground instance with `make run`.

## Provider checks

- `make ping-providers` (proxy chat smoke test; uses credits). Needs a running proxy and one `LLM_PROXY_TEST_MODEL_<PROVIDER>` variable per provider to test, e.g. `LLM_PROXY_TEST_MODEL_OPENAI=gpt-5-nano make ping-providers`.
- `make ping-providers-all` (same, with the cheap default models set in the makefile: `CHEAP_<PROVIDER>_MODEL`)
- Optional for both, and for `make validate-keys`: `LLM_PROXY_TEST_PROVIDERS` (comma-separated subset), `LLM_PROXY_TEST_TIMEOUT_S` (default 60 for the ping, 30 for validation). `LLM_PROXY_TEST_FORCE_ALL=1` runs a provider even when its key is not set locally. The ping skips `local` when the proxy has no local server set up (`LOCAL_BASE_URL` and `LOCAL_MODELS`), unless that variable is set.
- Ping targets use `LLM_PROXY_BASE_URL=http://localhost:6969` and the ping script normalizes local base URLs to port `6969`.
- `make validate-keys` (direct upstream key validation; free/read-only endpoints). For anthropic it reports whether a Claude Code token is saved in the database at `LLM_PROXY_DB_URL`, or set in `CLAUDE_CODE_OAUTH_TOKEN`.
- On server startup, llm-proxy runs the same free/read-only key validation logic as `make validate-keys` and caches results in-memory for the lifetime of the process.

## Web frontend

A Next.js trace viewer runs on port `3123` and queries Postgres directly; only the Speed and Balances pages also use the proxy.

The frontend reads `LLM_PROXY_DATABASE_URL` for its Postgres connection string (plain `postgresql://`, not the `+asyncpg` variant used by the Python backend). The Speed page also calls the proxy, at `LLM_PROXY_URL` (default `http://localhost:6969`; a trailing `/v1` is fine), for its regressions, and the Balances page for the balances.

```bash
export LLM_PROXY_DATABASE_URL="postgresql://postgres@myhost/llm-proxy"
make install-web   # once
make dev-web
```

It needs Postgres: it does not read the SQLite database.

- `make install-web` — install frontend dependencies
- `make dev-web` — start dev server on port `3123`
- `make build-web` — production build
- `make lint-web` — lint frontend code

### Searching traces

The search box on the Traces page looks through requests, responses, errors, models and request IDs, within the page's filters (time range included), and lists the best matches first, ranked with BM25. Every word must match, in any of its forms (`transcribe` finds `transcribing`); `"quoted words"` match as a phrase, `-word` excludes and `word*` matches a prefix.

Postgres has no BM25 without an extension, so the viewer keeps its own index, an SQLite FTS5 file in `web/.search-index/` (or `LLM_PROXY_SEARCH_INDEX_DIR`), and only reads from Postgres. Node's built-in SQLite does the work, so the viewer needs Node.js 22.13 or later.

- The first search builds the index, newest traces first, which takes several minutes for 30,000 traces; the page shows the progress and the matches so far. After that, each search adds the new traces first.
- The index holds the full text of the traces, readable only by the user running the viewer, and can be larger than the `traces` table. It can be deleted while the viewer is stopped: the next search rebuilds it.
- Images, embeddings and other base64 data, and numbers in JSON, aren't indexed.

### Running it under pm2

`make dev-web` is a development server tied to your terminal. To keep the viewer running, serve a production build under [pm2](https://pm2.keymetrics.io/), from `web/`:

```bash
export LLM_PROXY_DATABASE_URL="postgresql://postgres@myhost/llm-proxy"
cd web
npm ci
npm run build
pm2 start npm --name llm-proxy-web -- run start -- -H 0.0.0.0 -p 3123
pm2 save
```

- `LLM_PROXY_DATABASE_URL` must be set for `npm run build` as well as at start: without it the build stops with `LLM_PROXY_DATABASE_URL is not set`. pm2 records the variable with the process, so a restart needs no environment of its own.
- `pm2 save` writes the process list that `pm2 resurrect` restores, which is what brings the viewer back after a reboot (run `pm2 resurrect` from `pm2 startup`, or from a systemd unit).
- After pulling a change to `web/`: `npm ci && npm run build && pm2 restart llm-proxy-web`, with the variable exported, or `make deploy` from the checkout to pull and redeploy both the proxy and the viewer. `make deploy` builds the viewer with nvm's Node 24 whatever nvm's default is (`nvm install 24` once); pm2 keeps running it on the Node its entry was created with, so create that entry under Node 24 too.

Pages: Dashboard (`/`), Traces (`/traces` — split-pane with inline detail and [full-text search](#searching-traces)), Latency (`/latency` — one scatter plot per provider and response model (Model (out), default — Brave endpoint or REST upstream first path segment, so every TfL `Journey/...` request is one plot) or per provider: a dot per request over time, with lines at the 50th, 75th, 90th, 95th and 99th percentiles, computed in Postgres; successful requests only by default (toggleable), "Split by effort" (per-model plots only; on by default, unlike the dashboard's, since a model at two efforts is in effect two models) for a plot per requested reasoning effort and, above the plots, a bar chart of mean latency per model and effort (on the same log or linear scale; lighter bars: fewer than 10 requests), always split by Reasoning (out), whether the response reports reasoning (reasoning tokens or text), since a model can skip it at any effort (`not reported` when the response doesn't say, unless reasoning was requested off or the model doesn't reason by default), Effort (in) and Reasoning (out) filters to compare models on the same footing (efforts take the same levels as the dashboard's, below, but its `off`, `none` and `on` are one "no level" here, as Reasoning (out) tells them apart; embeddings, Brave and REST upstreams have neither, so any choice but All hides them), with splitting or filtering by either roughly doubling the load time over long ranges, log or linear scale, click a dot to open its trace), Speed (`/speed` — latency against output tokens (reasoning included), a dot per successful LLM request, with a line fitted over every model's calls together and one per model and effort ("Split by effort", on by default): where it meets zero tokens is the start-up time, its slope the time per token. The fit is Theil-Sen, as least squares follows the few very slow calls; a plot and its line are only shown with 10 requests or more and when latency rises with length at the 95% level (Kendall's test), and a note at the bottom of the page lists those left out and why; the statistics are done by the proxy with scipy (`llmproxy/speed.py`, `POST /stats/speed`), reached at `LLM_PROXY_URL` (default `http://localhost:6969`), and without it the page shows the dots alone), Cache Hits (`/cache-hits` — split-pane with inline detail), Cache Settings (`/cache-settings` — what the proxy caches and for how long: each REST upstream's cache time and extra forwarded headers, Brave (never cached) and the LLM response cache, with upstream calls, cache hits and hit rate over the chosen period; an upstream with traffic that is no longer configured is listed as not configured; the settings come from a snapshot the proxy saves at startup, so they show the configuration of the running proxy), Claude Code (`/claude-code` — see live subscription usage merged from the proxy and Claude Code's `statusLine` hook, inspect the proxy's last Claude Code request, and save or remove the subscription token for `anthropic/` requests), Balances (`/balances` — prepaid credit left at OpenRouter, DeepSeek and Moonshot, from the proxy's [`GET /balances`](#provider-balances)). The Claude Code page is the viewer's only write: it stores the token in the `settings` table, which the proxy creates at startup.

The dashboard's By Provider / Model and Cache Hit Rates tables each let you switch between grouping by response model (Model (out), the default, which hides the Model (in) column) and requested model (Model (in), with Model (out) the model the responses most often report, e.g. `gpt-5-nano` → `gpt-5-nano-2025-08-07`); a REST upstream is a single row, and Brave stays per endpoint. By Provider / Model defaults to successful calls only (toggleable; the Success column is hidden while it is on, since every row would read 100%). Its "Split by effort" checkbox (off by default, as it makes many more rows and roughly doubles the load time over long ranges) adds an Effort (in) column with one row per requested reasoning effort: the `reasoning_effort` or `reasoning.effort` the client sent, `off` when reasoning was switched off without one (`reasoning: {enabled: false}` or `thinking: {type: "disabled"}`), or `default` when neither was sent. For models whose own default is confirmed (`web/src/lib/model-defaults.ts`, with sources), requests that sent neither count under that instead: an effort, `none` for a model that doesn't reason unless asked, or `on` for one that reasons but has no effort levels. Claude's defaults differ between Anthropic's API (used until 13 Dec 2026) and Claude Code, so the table lists both. Add new models there, or they show as `default`. Providers don't report the effort they used, so there is no Effort (out). Cache Hit Rates hides 0-hit rows by default (toggleable). Below Cache Hit Rates, an API Failures table summarizes failed requests (`status_code` null or `>= 400`) by provider, response model (Model (out), resolved as in By Provider / Model; Brave endpoint; REST endpoint prefix) and status with the latest error and trace link. The Est. Cost column, and the cost-by-provider chart, are in USD and come from one of:

- **As charged:** the cost OpenRouter and Perplexity report in each response (`usage.cost`). Anthropic requests run on the Claude subscription, so they are estimated at API rates below: the cost the subscription covered. A row is marked partial when some of its successful calls didn't report one.
- **Estimated:** token counts × per-token prices from [models.dev](https://models.dev/api.json?type=all), with cache reads and writes at their own rates and no long-context tiers. The viewer fetches the price list server-side (5 s timeout), keeps it for 24 h, and on failure keeps the previous copy and waits 5 minutes before retrying; with no copy at all, these costs show `—`. So the `llm-proxy-web` process needs outbound access to models.dev. Models models.dev doesn't price are filled in from `LOCAL_PRICES` in `web/src/lib/pricing.ts`.
- **Per call:** Brave, at its plan price per successful call (search, including `llm/context`, $0.005); the monthly free credit isn't deducted.
- **Free:** the REST upstreams in `FREE_REST_UPSTREAMS` (`web/src/lib/pricing.ts`) show $0; any other REST upstream shows `—`.

## Database & observability

Every request and response is recorded in full in the `traces` table. A small `settings` table holds the Claude Code token (written by the trace viewer), the status the proxy reports back after each Claude Code run, and the cache settings the proxy saves at every startup for the viewer's Cache Settings page. Database access goes through SQLAlchemy, so the backend can be SQLite (the default) or Postgres; set it with `LLM_PROXY_DB_URL`.

- `make stats-sqlite` (per-model trace counts, token usage, cache hit rates)
- `make stats-postgres` (same stats from `LLM_PROXY_DATABASE_URL`)
- `make stats-postgres` requires `LLM_PROXY_DATABASE_URL` to be set and `psql` installed/on `PATH`

Token counts for LLM traces come from the `usage` object in the response. Brave and REST upstream responses carry no usage, so the proxy counts them itself with tiktoken (`o200k_base`, the GPT-4o/GPT-5 encoding; read it as an estimate of context size for other model families) and stores the results in the `tok_in` and `tok_out` columns. Tokens in are counted from the path, query string and body. Tokens out are counted from the response as the trace stores it (JSON re-serialised compactly, which is also what the REST cache serves). The vocabulary is downloaded on first use and loaded in the background at startup; until it has loaded, or if it can't be, the counts stay empty and requests are unaffected (to avoid the download in production, put the vocabulary file in a directory and point `TIKTOKEN_CACHE_DIR` at it). Traces recorded before this was added can be counted with `uv run python scripts/backfill_pass_through_tokens.py` (it uses `LLM_PROXY_DB_URL`, adds the columns if needed, and only touches rows that have no counts). The trace viewer's stats read these columns, so restart the proxy (which adds them) or run the backfill before redeploying the viewer.

## File map
```
.
├─ .gitignore               # Git ignore rules
├─ .python-version          # Python version pin
├─ CLAUDE.md                # Agent notes (gitignored, local only)
├─ makefile                 # Developer tasks (help/run/run-sqlite/stop/ping/validate/format/lint/test/stats-sqlite/stats-postgres/install-web/dev-web/build-web/lint-web)
├─ main.py                  # Uvicorn entrypoint for llmproxy.app:app
├─ pyproject.toml           # Dependencies + project metadata
├─ README.md                # Usage + env configuration
├─ uv.lock                  # Resolved dependency lockfile (gitignored, local only)
├─ scripts/
│  ├─ backfill_pass_through_tokens.py # tiktoken counts for Brave/REST traces recorded before they were counted
│  ├─ ping_providers.py     # Smoke tests against local proxy
│  ├─ stats_postgres.sql    # Traces-by-provider/model query for `make stats-postgres`
│  ├─ stop.sh               # Kill running llm-proxy instance by port
│  └─ validate_keys.py      # API key validation (free, no credits)
├─ tests/
│  ├─ __init__.py
│  ├─ conftest.py           # Stands a whitespace tokenizer in for tiktoken, so tests stay offline
│  ├─ test_cache_settings.py # Cache settings snapshot for the viewer: per-upstream cache times, no keys, save never fails
│  ├─ test_claude_code.py   # anthropic via Claude Code: prompt flattening, options, outcomes, retries, streaming, concurrency, settings
│  ├─ test_balances.py      # Provider balances: parsing per provider, keys sent, one failing leaves the others
│  ├─ test_brave.py         # Brave pass-through: forwarding, validation, tracing, retries, pacing, timeouts
│  ├─ test_gemini.py        # Gemini config builder tests (thinking/reasoning)
│  ├─ test_ratelimit.py     # Rate limiter tests (RPM/TPM, per-model limits, prefix matching, eviction, retry integration)
│  ├─ test_retry.py         # Retry delay parsing tests (Retry-After + Gemini SDK retry hints)
│  ├─ test_speed.py         # Speed page statistics: line, outliers, why a line is omitted, endpoint
│  ├─ test_tokens.py        # Pass-through token counting: request/response text, degradation
│  ├─ test_response_cache.py # Response cache, idempotency cross-endpoint rejection, empty input validation, degenerate response rejection, tool-call turns replayed
│  ├─ test_openai_prompt_cache.py # OPENAI_PROMPT_CACHE_MODE: GPT-5.6+ gate, injection rules, body sent upstream
│  ├─ test_rest.py          # Generic REST pass-through: forwarding, key injection, TTL cache, retries by method, status
│  ├─ test_payload_passthrough.py  # Schema extra-field passthrough + URL builder tests
│  └─ test_main_preflight.py # Preflight checks: --require-db-url, DB URL validation, missing API keys
├─ llmproxy/
│  ├─ __init__.py           # Package version
│  ├─ app.py                # FastAPI app, routing, proxy logic (chat + embeddings), compatibility endpoints, streaming SSE parse
│  ├─ balances.py           # GET /balances: prepaid credit at OpenRouter, DeepSeek and Moonshot, for the viewer's Balances page
│  ├─ brave.py              # Brave Search pass-through (/brave/res/v1/{path}) + per-second pacer
│  ├─ cache_settings.py     # Snapshot of what is cached and for how long, saved at startup for the viewer's Cache Settings page
│  ├─ claude_code.py        # anthropic transport: Claude Agent SDK (Claude Code CLI) with a subscription token
│  ├─ constants.py          # Package name, validation timeout
│  ├─ db.py                 # SQLAlchemy async engine + traces/cache_hits/settings tables + DB URL redaction
│  ├─ errors.py             # The proxy's own error envelope, shared by every route
│  ├─ gemini.py             # Gemini SDK adapter (chat + embeddings) + OpenAI response mapping
│  ├─ libraries.md          # Library reference notes (httpx.AsyncClient)
│  ├─ messages.py           # Text extraction from OpenAI message content (shared by the SDK adapters)
│  ├─ models.py             # Concurrent per-provider model listing (anthropic: models.dev + Claude Code aliases), models.dev enrichment + disk caching
│  ├─ openai.py             # OpenAI response/chunk builders (chat completion, stream chunk, done chunk, embedding response, usage mapping)
│  ├─ providers.py          # Provider parsing, default model, auth config, base URL + endpoint URL builders (chat + embeddings)
│  ├─ ratelimit.py          # Client-side rate limiter (sliding window, RPM + TPM, per-model limits, stale eviction)
│  ├─ rest.py               # Generic REST pass-through (/rest/{name}/{path}) with opt-in TTL cache
│  ├─ retry.py              # Retry config, Retry-After parsing, Gemini retry-hint parsing, backoff delay
│  ├─ settings.py           # Key/value settings table shared with the trace viewer (Claude Code token + status)
│  ├─ speed.py              # Start-up time and time per token (scipy regression + significance test) for the viewer's Speed page
│  ├─ schemas.py            # Pydantic request models (ChatCompletionRequest, EmbeddingRequest; model optional, extra=allow)
│  ├─ tokens.py             # tiktoken counts for the pass-throughs (traces.tok_in / tok_out)
│  ├─ tracing.py            # Trace persistence (asyncio.shield), cache-hit logging, idempotency + response-cache + REST TTL-cache lookup
│  ├─ utility.py            # Logging helpers (validation result formatting)
│  └─ validation.py         # Concurrent provider key validation + in-memory caching
└─ web/                      # Next.js trace viewer frontend (App Router, TypeScript, Tailwind)
   ├─ package.json           # Frontend deps (next, react, tailwindcss, pg)
   ├─ next.config.ts         # Next.js config
   ├─ src/lib/db.ts          # Shared Postgres pool (pg.Pool, LLM_PROXY_DATABASE_URL)
   ├─ src/lib/search-index.ts # BM25 index of the traces (SQLite FTS5), kept up to date by trace-search.ts
   ├─ src/app/               # Pages: dashboard (/), traces (split-pane), latency (scatter per model), cache hits (split-pane), cache settings, Claude Code token + status, balances
   ├─ src/app/api/traces/    # API routes querying Postgres directly
   ├─ src/app/api/claude-code/ # GET/PUT/DELETE the Claude Code token in the settings table
   ├─ src/app/api/balances/  # GET the provider balances from the proxy
   ├─ src/app/api/cache-settings/ # GET the proxy's cache settings snapshot + upstream calls and cache hits per provider
   └─ src/components/        # Nav, JsonTree, BarChart, LatencyScatter, MeanLatencyBars, TraceTable, CacheHitDetailPanel, filters, badges
```
