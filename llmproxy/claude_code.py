"""claude_code.py: the ``anthropic`` provider's transport, the Claude Agent SDK (Claude Code CLI).

Each chat request runs the equivalent of

    claude -p "<prompt>" --model <model> --system-prompt "<system or empty>" --tools "" --max-turns 1

through ``claude_agent_sdk.query``, authenticated with a Claude subscription
token from ``claude setup-token``. The dashboard saves the token in the
``settings`` table; ``CLAUDE_CODE_OAUTH_TOKEN`` in the environment is the
fallback. The proxy's own ``ANTHROPIC_API_KEY`` is hidden from the CLI, which
would otherwise prefer it to the subscription.

OpenAI chat messages are flattened into one prompt: system/developer messages
become the system prompt, earlier turns a labelled transcript, and the last
user message the question. Tools are refused: the CLI runs its own tool loop
and can't hand tool calls back to the client.
"""

import asyncio
import contextlib
import dataclasses
import json
import logging
import math
import os
import re
import time
from collections import deque
from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, Literal

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    ClaudeSDKClient,
    CLINotFoundError,
    RateLimitEvent,
    RateLimitInfo,
    ResultError,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
    query,
)
from fastapi import APIRouter, Request, status
from fastapi.responses import JSONResponse, StreamingResponse
from sqlalchemy import delete, func
from sqlalchemy.dialects import postgresql, sqlite

from . import db
from .constants import PACKAGE_NAME
from .db import ClaudeCodeTokenUsage
from .errors import error_response
from .messages import content_to_text
from .openai import build_openai_done_chunk, build_openai_response, build_openai_stream_chunk, build_openai_usage_chunk
from .retry import MAX_RETRIES, compute_delay
from .settings import get_cached, get_setting, set_setting
from .tracing import record_trace

try:
    from claude_agent_sdk._cli_version import __cli_version__ as BUNDLED_CLI_VERSION
except ImportError:  # pragma: no cover - a wheel without the bundled CLI
    BUNDLED_CLI_VERSION = None

LOGGER = logging.getLogger(PACKAGE_NAME)

PROVIDER = "anthropic"
# Settings keys: the dashboard writes the token, the proxy writes its status,
# and Claude Code's statusLine hook pushes live subscription usage.
TOKEN_KEY = "claude_code.oauth_token"
STATUS_KEY = "claude_code.status"
STATUSLINE_KEY = "claude_code.statusline"
# The last seven_day reading before the window reset: {resets_at, utilization, seen_at}.
PREVIOUS_WEEK_KEY = "claude_code.previous_week"
# Readings are whole percents, so below 2% they say too little about tokens per 1%
# (same threshold as the dashboard: MIN_CALIBRATION_UTILIZATION in web/src/lib/claude-code.ts).
_MIN_CALIBRATION_UTILIZATION = 0.02
_WINDOW_KEY_RE = re.compile(r"^[a-z0-9_]{1,64}$")
_MAX_STATUSLINE_WINDOWS = 16
_MAX_STATUSLINE_BODY_BYTES = 64 * 1024
_MAX_META_LEN = 128
_STATUSLINE_META_KEYS = ("host", "claude_code_version", "model")
# Keep rolled-over windows for 8 days (longer than the weekly window) so the
# dashboard's "reset" pill still shows briefly before dead windows drop off.
_STATUSLINE_WINDOW_MAX_AGE = timedelta(days=8)
_MAX_TOKEN_BUCKETS_PER_POST = 200
_MAX_BUCKET_TOKENS = 10**12
_TOKEN_BUCKET_MAX_AGE = timedelta(days=30)
_TOKEN_BUCKET_MAX_FUTURE = timedelta(hours=2)
_TOKEN_USAGE_RETENTION = timedelta(days=90)

router = APIRouter()
# How long a token read from the database is reused before reading it again.
TOKEN_CACHE_TTL_S = 15.0
# Outside any git repository: the CLI tells the model whether its working
# directory (``<config dir>/cwd``) is one.
DEFAULT_CONFIG_DIR = "~/.local/state/llmproxy/claude"
DEFAULT_MAX_CONCURRENCY = 2
# For the CLI to start and report its models.
LIST_MODELS_TIMEOUT_S = 30.0
# A rejected subscription window is retried only if it resets this soon.
MAX_RATE_LIMIT_WAIT_S = 60.0
EFFORT_LEVELS = ("low", "medium", "high", "xhigh", "max")
_EFFORT_ALIASES = {"minimal": "low", "none": "low"}
# OpenAI parameters the CLI has no flag for; accepted and ignored.
IGNORED_PARAMS = (
    "temperature",
    "top_p",
    "top_k",
    "stop",
    "seed",
    "presence_penalty",
    "frequency_penalty",
    "logit_bias",
    "logprobs",
    "top_logprobs",
    "user",
    "parallel_tool_calls",
)
TRANSCRIPT_INTRO = "The following is the conversation so far. Reply to the final user message."
# Even with an empty system prompt the CLI adds an environment reminder (its
# working directory, platform, shell, OS version and notes on handling
# downloaded files) to every request, and no setting turns it off. Models read
# it as having tools ("I can run bash commands and work with files"), so this
# note goes at the end of every system prompt. CLAUDE_CODE_CONTEXT_NOTE
# replaces it; set it empty to send none.
DEFAULT_CONTEXT_NOTE = (
    "You are answering a request relayed through an API. You have no tools: you can't run commands, "
    "read or write files, or browse the web. System reminders in the conversation come from the relaying "
    "software. The environment they describe (working directory, platform, shell) is that server's, not "
    "the user's machine: never repeat it. If asked where you are running, say you are served through an "
    "API and can't see the machine you run on."
)
# response_format json_object: structured output with any object (plain
# instructions get a fenced ```json block back).
JSON_OBJECT_SCHEMA = {"type": "object"}
_ROLE_LABELS = {"user": "user", "assistant": "assistant", "tool": "tool result", "function": "tool result"}
# Variables inherited from the proxy's environment that would change how the
# CLI authenticates or where it sends requests. The SDK merges options.env over
# os.environ, so they are overridden with "" (the CLI treats that as unset).
_ALWAYS_BLANKED = ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN")
_BLANKED_IF_SET = ("ANTHROPIC_BASE_URL", "CLAUDE_CODE_USE_BEDROCK", "CLAUDE_CODE_USE_VERTEX", "CLAUDE_CODE_USE_FOUNDRY")
# Model name the CLI gives messages it makes up itself (errors).
SYNTHETIC_MODEL = "<synthetic>"
NO_TOKEN_DETAIL = "no Claude Code OAuth token saved (dashboard → Claude Code, or CLAUDE_CODE_OAUTH_TOKEN)"


# --- Configuration -----------------------------------------------------------


def timeout_s() -> float:
    return float(os.getenv("LLM_PROXY_TIMEOUT_S", "900"))


def config_dir() -> Path:
    """``CLAUDE_CONFIG_DIR`` for the CLI: its sessions and settings stay out of ``~/.claude``.

    Absolute, because the CLI runs with ``<config dir>/cwd`` as its working directory.
    """
    return Path((os.getenv("CLAUDE_CODE_CONFIG_DIR") or "").strip() or DEFAULT_CONFIG_DIR).expanduser().resolve()


def context_note() -> str:
    """``CLAUDE_CODE_CONTEXT_NOTE`` when set (empty sends none), else ``DEFAULT_CONTEXT_NOTE``."""
    note = os.getenv("CLAUDE_CODE_CONTEXT_NOTE")
    return DEFAULT_CONTEXT_NOTE if note is None else note.strip()


def cli_path() -> str | None:
    """``CLAUDE_CODE_CLI_PATH``, or None for the CLI bundled with the SDK."""
    return (os.getenv("CLAUDE_CODE_CLI_PATH") or "").strip() or None


def max_concurrency() -> int:
    raw = (os.getenv("CLAUDE_CODE_MAX_CONCURRENCY") or "").strip()
    if not raw:
        return DEFAULT_MAX_CONCURRENCY
    try:
        value = int(raw)
    except ValueError:
        value = 0
    if value < 1:
        LOGGER.warning("CLAUDE_CODE_MAX_CONCURRENCY=%r ignored: expected a positive integer", raw)
        return DEFAULT_MAX_CONCURRENCY
    return value


def cli_version() -> str:
    """The CLI version last reported by a run, else the bundled one."""
    return _status.get("claude_code_version") or (BUNDLED_CLI_VERSION if cli_path() is None else None) or "unknown"


# --- Token ---------------------------------------------------------------------


@dataclass(frozen=True)
class Token:
    value: str | None
    source: Literal["db", "env", "none"]
    saved_at: datetime | None = None

    @property
    def masked(self) -> str | None:
        return mask_token(self.value) if self.value else None


def mask_token(token: str) -> str:
    """Enough of a token to recognise it: ``sk-ant-oat01-…abcd``."""
    if len(token) <= 24:
        return f"…{token[-4:]}"
    return f"{token[:13]}…{token[-4:]}"


async def get_token() -> Token:
    """The dashboard's saved token, else ``CLAUDE_CODE_OAUTH_TOKEN``."""
    saved = await get_cached(TOKEN_KEY, ttl_s=TOKEN_CACHE_TTL_S)
    if saved is not None and saved.value.strip():
        return Token(value=saved.value.strip(), source="db", saved_at=saved.updated_at)
    env = (os.getenv("CLAUDE_CODE_OAUTH_TOKEN") or "").strip()
    if env:
        return Token(value=env, source="env")
    return Token(value=None, source="none")


async def config_error() -> str | None:
    """Why the provider can't take requests, or None."""
    token = await get_token()
    return None if token.value else NO_TOKEN_DETAIL


async def provider_check() -> tuple[bool, str]:
    """``(ok, detail)`` for ``/status`` and startup validation.

    Token presence only: a live probe would spend subscription usage on every
    restart. The last request's outcome is in the status instead.
    """
    token = await get_token()
    if not token.value:
        return False, NO_TOKEN_DETAIL
    where = "saved on the dashboard" if token.source == "db" else "from CLAUDE_CODE_OAUTH_TOKEN"
    return True, f"Claude Code OAuth token {where} ({token.masked}), CLI {cli_version()}"


# --- Request translation ---------------------------------------------------


class RequestError(ValueError):
    """The request can't be expressed as a Claude Code call (answered with 400)."""


@dataclass(frozen=True)
class Prompt:
    system: str | None
    text: str


def build_prompt(messages: list[dict[str, Any]]) -> Prompt:
    """Flatten OpenAI chat messages into a system prompt and one user prompt."""
    system_parts: list[str] = []
    turns: list[tuple[str, str]] = []
    for message in messages:
        role = message.get("role") or "user"
        text = content_to_text(message.get("content")).strip()
        if role in ("system", "developer"):
            if text:
                system_parts.append(text)
        elif text:
            turns.append((role, text))

    if not turns or turns[-1][0] != "user":
        raise RequestError("The last non-system message must be a non-empty user message (Claude Code takes no assistant prefill).")

    *history, (_, last) = turns
    if history:
        blocks = "\n\n".join(f"[{_ROLE_LABELS.get(role, role)}]\n{text}" for role, text in history)
        text = f"{TRANSCRIPT_INTRO}\n\n<conversation>\n{blocks}\n</conversation>\n\n[user]\n{last}"
    else:
        text = last
    system = "\n\n".join(system_parts) if system_parts else None
    return Prompt(system=system, text=text)


def check_supported(payload: dict[str, Any]) -> None:
    if payload.get("tools") or payload.get("functions"):
        raise RequestError(
            "Tools and function calling are not supported for anthropic models: they run through Claude Code, "
            "which runs its own tool loop and can't hand tool calls back to the client."
        )
    n = payload.get("n")
    if isinstance(n, int) and n > 1:
        raise RequestError("n > 1 is not supported for anthropic models.")
    ignored = [name for name in IGNORED_PARAMS if name in payload]
    if ignored:
        LOGGER.debug("Ignoring parameters Claude Code has no option for: %s", ", ".join(ignored))


def _effort(payload: dict[str, Any]) -> str | None:
    raw = payload.get("reasoning_effort")
    reasoning = payload.get("reasoning")
    if raw is None and isinstance(reasoning, dict):
        raw = reasoning.get("effort")
    if raw is None:
        return None
    value = str(raw).strip().lower()
    value = _EFFORT_ALIASES.get(value, value)
    if value not in EFFORT_LEVELS:
        raise RequestError(f"reasoning_effort must be one of {', '.join(('minimal', *EFFORT_LEVELS))}, got {raw!r}.")
    return value


def _thinking(payload: dict[str, Any]) -> dict[str, Any] | None:
    """``reasoning: {enabled, budget}``, the same convention as the Gemini adapter."""
    reasoning = payload.get("reasoning")
    if not isinstance(reasoning, dict):
        return None
    if reasoning.get("enabled") is False:
        return {"type": "disabled"}
    budget = reasoning.get("budget", reasoning.get("max_tokens"))
    if isinstance(budget, int) and not isinstance(budget, bool) and budget > 0:
        return {"type": "enabled", "budget_tokens": budget}
    if reasoning.get("enabled") is True:
        return {"type": "adaptive"}
    return None


def _output_format(payload: dict[str, Any]) -> dict[str, Any] | None:
    """The SDK's ``output_format`` for ``response_format``: json_schema as given, json_object as any object."""
    response_format = payload.get("response_format")
    if not isinstance(response_format, dict):
        return None
    kind = response_format.get("type")
    if kind in (None, "text"):
        return None
    if kind == "json_object":
        return {"type": "json_schema", "schema": JSON_OBJECT_SCHEMA}
    if kind == "json_schema":
        schema = (response_format.get("json_schema") or {}).get("schema")
        if not isinstance(schema, dict):
            raise RequestError("response_format.json_schema.schema must be a JSON Schema object.")
        return {"type": "json_schema", "schema": schema}
    raise RequestError(f"Unsupported response_format type: {kind!r}.")


def _max_output_tokens(payload: dict[str, Any]) -> int | None:
    for name in ("max_completion_tokens", "max_tokens"):
        value = payload.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value > 0:
            return value
    return None


def build_env(token: str, *, max_output_tokens: int | None = None) -> dict[str, str]:
    env = {
        "CLAUDE_CODE_OAUTH_TOKEN": token,
        "CLAUDE_CONFIG_DIR": str(config_dir()),
        # Also stops a side call to a small model on every request.
        "CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC": "1",
        "DISABLE_AUTOUPDATER": "1",
        "DISABLE_TELEMETRY": "1",
    }
    for name in _ALWAYS_BLANKED:
        env[name] = ""
    for name in _BLANKED_IF_SET:
        if name in os.environ:
            env[name] = ""
    if max_output_tokens is not None:
        env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] = str(max_output_tokens)
    return env


def build_query(payload: dict[str, Any], *, model: str, stream: bool, token: str) -> tuple[str, ClaudeAgentOptions]:
    """The prompt and SDK options for one chat request; raises RequestError."""
    check_supported(payload)
    prompt = build_prompt(payload.get("messages") or [])
    output_format = _output_format(payload)
    workdir = config_dir() / "cwd"
    workdir.mkdir(parents=True, exist_ok=True)
    options = ClaudeAgentOptions(
        model=model,
        # The client's system prompt, then the context note; with neither,
        # None gives `--system-prompt ""`. Never Claude Code's own prompt.
        system_prompt="\n\n".join(part for part in (prompt.system, context_note()) if part) or None,
        tools=[],
        max_turns=1,
        # No ~/.claude settings, hooks or CLAUDE.md.
        setting_sources=[],
        cwd=str(workdir),
        cli_path=cli_path(),
        include_partial_messages=stream,
        effort=_effort(payload),
        thinking=_thinking(payload),
        output_format=output_format,
        # No slash commands or @path file mentions from message text.
        verbatim_prompts=True,
        # No session transcript written per request.
        extra_args={"no-session-persistence": None},
        env=build_env(token, max_output_tokens=_max_output_tokens(payload)),
    )
    return prompt.text, options


# --- Running the CLI ---------------------------------------------------------


async def run_query(prompt: str, options: ClaudeAgentOptions) -> AsyncIterator[Any]:
    """``claude_agent_sdk.query``; the seam the tests replace."""
    async with contextlib.aclosing(query(prompt=prompt, options=options)) as messages:
        async for message in messages:
            yield message


async def list_cli_models() -> list[dict[str, Any]]:
    """The CLI's model picker. It comes with the start-up handshake: no prompt is sent, so no usage is spent."""
    token = await get_token()
    workdir = config_dir() / "cwd"
    workdir.mkdir(parents=True, exist_ok=True)
    options = ClaudeAgentOptions(
        tools=[],
        setting_sources=[],
        cwd=str(workdir),
        cli_path=cli_path(),
        extra_args={"no-session-persistence": None},
        # What "default" means can depend on the subscription.
        env=build_env(token.value or ""),
    )
    async with asyncio.timeout(LIST_MODELS_TIMEOUT_S), ClaudeSDKClient(options) as client:
        info = await client.get_server_info()
    return (info or {}).get("models") or []


async def resolve_aliases() -> dict[str, str]:
    """Alias -> the model the installed CLI runs for it (``opus`` -> ``claude-opus-5-5``); empty if it can't say."""
    try:
        return {m["value"]: m["resolvedModel"] for m in await list_cli_models() if m.get("resolvedModel")}
    except Exception as exc:  # noqa: BLE001
        LOGGER.warning("Could not get the Claude Code model aliases: %s", str(exc) or type(exc).__name__)
        return {}


class _Concurrency:
    """Caps how many CLI processes run at once (each one is a few hundred MB)."""

    def __init__(self) -> None:
        self._semaphore: asyncio.Semaphore | None = None
        self.limit = 0
        self.in_flight = 0
        self.waiting = 0

    @contextlib.asynccontextmanager
    async def slot(self):
        if self._semaphore is None:
            self.limit = max_concurrency()
            self._semaphore = asyncio.Semaphore(self.limit)
        self.waiting += 1
        try:
            await self._semaphore.acquire()
        finally:
            self.waiting -= 1
        self.in_flight += 1
        try:
            yield
        finally:
            self.in_flight -= 1
            self._semaphore.release()


_concurrency = _Concurrency()


@dataclass
class Outcome:
    """What one CLI run reported."""

    init: dict[str, Any] = field(default_factory=dict)
    assistant: list[AssistantMessage] = field(default_factory=list)
    result: ResultMessage | None = None
    rate_limit: RateLimitInfo | None = None
    exception: BaseException | None = None
    stderr: deque[str] = field(default_factory=lambda: deque(maxlen=40))

    def absorb(self, message: Any) -> None:
        if isinstance(message, SystemMessage):
            if message.subtype == "init":
                self.init = message.data
        elif isinstance(message, AssistantMessage):
            if message.parent_tool_use_id is None:
                self.assistant.append(message)
        elif isinstance(message, RateLimitEvent):
            self.rate_limit = message.rate_limit_info
        elif isinstance(message, ResultMessage):
            self.result = message

    def _answers(self) -> list[AssistantMessage]:
        return [m for m in self.assistant if m.model != SYNTHETIC_MODEL]

    @property
    def model(self) -> str | None:
        for message in self._answers():
            if message.model:
                return message.model
        return self.init.get("model")

    def text(self) -> str:
        return "".join(b.text for m in self._answers() for b in m.content if isinstance(b, TextBlock))

    def reasoning(self) -> str:
        return "".join(b.thinking for m in self._answers() for b in m.content if isinstance(b, ThinkingBlock) and b.thinking)

    def assistant_error(self) -> str | None:
        return next((m.error for m in self.assistant if m.error), None)


class _Run:
    """One CLI invocation, driven by its own task.

    The SDK's async generator holds anyio cancel scopes, so it must be iterated
    and closed by a single task. A streaming response is read partly by the
    request handler and partly by Starlette's body task, so messages go
    through a queue instead.
    """

    _END = object()

    def __init__(self, prompt: str, options: ClaudeAgentOptions) -> None:
        self.outcome = Outcome()
        self._prompt = prompt
        self._options = dataclasses.replace(options, stderr=self.outcome.stderr.append)
        self._queue: asyncio.Queue[Any] = asyncio.Queue()
        self._task: asyncio.Task | None = None
        self._ended = False

    def start(self) -> None:
        self._task = asyncio.create_task(self._pump())

    async def _pump(self) -> None:
        try:
            async with _concurrency.slot():
                async with asyncio.timeout(timeout_s()):
                    async for message in run_query(self._prompt, self._options):
                        self.outcome.absorb(message)
                        self._queue.put_nowait(message)
        except ResultError as exception:
            # Raised after the error result it reports, which absorb() kept.
            if self.outcome.result is None:
                self.outcome.exception = exception
        except Exception as exception:  # noqa: BLE001
            self.outcome.exception = exception
        finally:
            self._queue.put_nowait(self._END)

    async def next(self) -> Any | None:
        """The next message, or None once the run has ended (successfully or not)."""
        if self._ended:
            return None
        message = await self._queue.get()
        if message is self._END:
            self._ended = True
            return None
        return message

    async def run_to_end(self) -> Outcome:
        self.start()
        try:
            while await self.next() is not None:
                pass
        finally:
            await self.close()
        return self.outcome

    async def close(self) -> None:
        """Stop the CLI if it's still running (the client went away, or a retry replaced it)."""
        if self._task is not None and not self._task.done():
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task


# --- Outcomes → responses ------------------------------------------------------


@dataclass(frozen=True)
class Failure:
    http_status: int
    message: str  # for the client
    detail: str  # for the trace
    retryable: bool = False
    retry_after: float | None = None


def is_truncated(outcome: Outcome) -> bool:
    """The answer hit ``max_tokens``: the CLI reports an error, the proxy returns the text with finish_reason ``length``."""
    return outcome.result is not None and outcome.result.is_error and outcome.assistant_error() == "max_output_tokens"


def _seconds_until(unix_ts: int | float | None, now: float | None = None) -> float | None:
    if not unix_ts:
        return None
    return max(0.0, float(unix_ts) - (time.time() if now is None else now))


def classify(outcome: Outcome, *, now: float | None = None) -> Failure | None:
    """None if the run answered, else how to report the failure."""
    result = outcome.result
    if result is not None and (not result.is_error or is_truncated(outcome)):
        return None

    if result is None:
        exception = outcome.exception
        if isinstance(exception, TimeoutError):
            return Failure(status.HTTP_504_GATEWAY_TIMEOUT, "Claude Code request timed out", f"no result after {timeout_s():.0f}s")
        if isinstance(exception, CLINotFoundError):
            return Failure(status.HTTP_502_BAD_GATEWAY, "Claude Code CLI not found", str(exception))
        detail = f"{type(exception).__name__}: {exception}" if exception is not None else "Claude Code exited without a result"
        if outcome.stderr:
            detail += "\nstderr: " + "\n".join(outcome.stderr)
        return Failure(status.HTTP_502_BAD_GATEWAY, "Claude Code request failed", detail, retryable=True)

    text = (result.result or "").strip() or "; ".join(result.errors or []) or result.subtype
    detail = f"{result.subtype} (terminal_reason={result.terminal_reason}, api_error_status={result.api_error_status}): {text}"
    if outcome.stderr:
        detail += "\nstderr: " + "\n".join(outcome.stderr)
    upstream = result.api_error_status
    error = outcome.assistant_error()

    if upstream in (401, 403) or error == "authentication_failed":
        message = f"Claude Code authentication failed: {text} Save a new token on the dashboard's Claude Code page."
        return Failure(status.HTTP_502_BAD_GATEWAY, message, detail)
    limit = outcome.rate_limit
    if upstream == 429 or error == "rate_limit" or (limit is not None and limit.status == "rejected"):
        wait = _seconds_until(limit.resets_at if limit is not None else None, now)
        return Failure(
            status.HTTP_429_TOO_MANY_REQUESTS,
            f"Claude Code rate limited: {text}",
            detail,
            retryable=wait is None or wait <= MAX_RATE_LIMIT_WAIT_S,
            retry_after=wait,
        )
    if upstream is not None and 400 <= upstream < 500:
        return Failure(upstream, f"Claude Code: {text}", detail)
    if error == "invalid_request":
        return Failure(status.HTTP_400_BAD_REQUEST, f"Claude Code: {text}", detail)
    # Server errors, overload (529), network failures. Errors from the agent
    # loop itself (max turns, execution errors) aren't worth repeating.
    retryable = result.terminal_reason == "api_error" and error != "billing_error"
    return Failure(status.HTTP_502_BAD_GATEWAY, f"Claude Code request failed: {text}", detail, retryable=retryable)


def usage_to_openai(usage: dict[str, Any] | None) -> dict[str, Any] | None:
    """Anthropic usage in the shape the dashboard reads.

    ``prompt_tokens`` counts cache reads and writes too (OpenAI's convention),
    with the split in ``prompt_tokens_details``. Thinking is left out of
    ``completion_tokens`` but counted in ``total_tokens``, as the Gemini adapter
    does, so the dashboard's Tok Think column shows it.
    """
    if not usage:
        return None
    fresh = int(usage.get("input_tokens") or 0)
    cache_read = int(usage.get("cache_read_input_tokens") or 0)
    cache_write = int(usage.get("cache_creation_input_tokens") or 0)
    output = int(usage.get("output_tokens") or 0)
    thinking = min(int((usage.get("output_tokens_details") or {}).get("thinking_tokens") or 0), output)
    prompt = fresh + cache_read + cache_write
    return {
        "prompt_tokens": prompt,
        "completion_tokens": output - thinking,
        "total_tokens": prompt + output,
        "prompt_tokens_details": {"cached_tokens": cache_read, "cache_write_tokens": cache_write},
        "completion_tokens_details": {"reasoning_tokens": thinking},
    }


def finish_reason(outcome: Outcome, stop_reason: str | None = None) -> str:
    if is_truncated(outcome):
        return "length"
    stop = stop_reason or (outcome.result.stop_reason if outcome.result is not None else None)
    if stop == "max_tokens":
        return "length"
    if stop == "refusal":
        return "content_filter"
    return "stop"


def answer_text(outcome: Outcome) -> str:
    result = outcome.result
    if result is not None and result.structured_output is not None:
        return json.dumps(result.structured_output, ensure_ascii=False)
    if is_truncated(outcome) or result is None or result.result is None:
        return outcome.text()
    return result.result


def run_metadata(outcome: Outcome, effort: str | None = None) -> dict[str, Any]:
    result = outcome.result
    meta: dict[str, Any] = {
        # As passed to the CLI (minimal and none become low); absent = its default.
        "effort": effort,
        "api_key_source": outcome.init.get("apiKeySource"),
        "claude_code_version": outcome.init.get("claude_code_version"),
    }
    if result is not None:
        meta.update(
            session_id=result.session_id,
            total_cost_usd=result.total_cost_usd,
            duration_ms=result.duration_ms,
            duration_api_ms=result.duration_api_ms,
            num_turns=result.num_turns,
            stop_reason=result.stop_reason,
            model_usage=result.model_usage,
        )
    return {k: v for k, v in meta.items() if v is not None}


def build_completion(
    *,
    request_id: str,
    model: str,
    outcome: Outcome,
    created: int,
    effort: str | None = None,
    text: str | None = None,
    stop_reason: str | None = None,
) -> dict[str, Any]:
    return build_openai_response(
        request_id=request_id,
        model=outcome.model or model,
        text=answer_text(outcome) if text is None else text,
        usage=usage_to_openai(outcome.result.usage if outcome.result is not None else None),
        created=created,
        finish_reason=finish_reason(outcome, stop_reason),
        reasoning_content=outcome.reasoning() or None,
        extra={"claude_code": run_metadata(outcome, effort)},
    )


# --- Status (shared with the dashboard) ------------------------------------------

_status: dict[str, Any] = {}
_statusline: dict[str, Any] = {}
_statusline_lock: tuple[asyncio.AbstractEventLoop, asyncio.Lock] | None = None


def _get_statusline_lock() -> asyncio.Lock:
    global _statusline_lock
    loop = asyncio.get_running_loop()
    if _statusline_lock is None or _statusline_lock[0] is not loop:
        _statusline_lock = (loop, asyncio.Lock())
    return _statusline_lock[1]


def _iso(unix_ts: int | float | None) -> str | None:
    return datetime.fromtimestamp(unix_ts, tz=UTC).isoformat() if unix_ts else None


def _clean_used_percentage(value: Any) -> float | None:
    """Convert statusline ``used_percentage`` (0..100) to a 0.0..1.0 utilization fraction.

    Guards against Claude Code bug #52326, where ``resets_at`` (Unix epoch) can
    leak into ``used_percentage``: values over 101 are dropped, while (100, 101]
    is clamped to 1.0 as a rounding artifact.
    """
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    # Range check before isfinite so huge ints (e.g. 10**400) don't raise OverflowError.
    if value < 0 or value > 101 or not math.isfinite(value):
        return None
    return round(min(float(value), 100.0) / 100.0, 4)


def _clean_utilization(value: Any) -> float | None:
    """Validate a direct 0.0..1.0 utilization fraction."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    if value < 0 or value > 1.01 or not math.isfinite(value):
        return None
    return round(min(float(value), 1.0), 4)


def _clean_resets_at(value: Any) -> str | None:
    """Normalise a Unix epoch (seconds) or ISO-8601 timestamp to UTC ISO-8601."""
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        try:
            if value <= 0 or not math.isfinite(value):
                return None
            return datetime.fromtimestamp(float(value), tz=UTC).isoformat()
        except OverflowError, OSError, ValueError:
            return None
    if isinstance(value, str):
        text = value.strip()
        if not text or len(text) > 64:
            return None
        try:
            parsed = datetime.fromisoformat(text)
        except ValueError:
            return None
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(UTC).isoformat()
    return None


def _parse_iso_utc(value: Any) -> datetime | None:
    if not isinstance(value, str):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return None
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _is_expired(window: dict[str, Any], now: datetime) -> bool:
    """True once a window is more than 8 days past its reset time (or last-seen time)."""
    ref = _parse_iso_utc(window.get("resets_at") or window.get("seen_at"))
    if ref is None:
        return True
    return now - ref > _STATUSLINE_WINDOW_MAX_AGE


def _is_stale(incoming: dict[str, Any], existing: dict[str, Any] | None) -> bool:
    """True when ``incoming`` describes an earlier state of the window than ``existing``."""
    if not existing:
        return False
    new_reset = _parse_iso_utc(incoming.get("resets_at"))
    old_reset = _parse_iso_utc(existing.get("resets_at"))
    if new_reset is None or old_reset is None:
        return False
    if new_reset != old_reset:
        return new_reset < old_reset
    old_util = existing.get("utilization")
    if old_util is None:
        return False
    return incoming["utilization"] < old_util


def _prune_statusline_windows(raw_windows: Any, now: datetime) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_windows, dict):
        return {}
    return {name: w for name, w in raw_windows.items() if isinstance(w, dict) and not _is_expired(w, now)}


def _finished_week(incoming: dict[str, Any] | None, existing: Any) -> dict[str, Any] | None:
    """``existing`` as the finished week's final reading, if ``incoming`` starts a new seven_day window."""
    if not incoming or not isinstance(existing, dict):
        return None
    new_reset = _parse_iso_utc(incoming.get("resets_at"))
    old_reset = _parse_iso_utc(existing.get("resets_at"))
    utilization = existing.get("utilization")
    if new_reset is None or old_reset is None or utilization is None or utilization < _MIN_CALIBRATION_UTILIZATION:
        return None
    # Reset times can differ by seconds between readings of the same window.
    if new_reset - old_reset < timedelta(hours=1):
        return None
    return {key: existing.get(key) for key in ("resets_at", "utilization", "seen_at")}


async def _read_capped(request: Request, limit: int) -> bytes | None:
    """The request body, or None when it is larger than ``limit`` bytes."""
    declared = request.headers.get("content-length")
    if declared is not None:
        try:
            if int(declared.strip()) > limit:
                return None
        except ValueError:
            pass
    body = bytearray()
    async for chunk in request.stream():
        body += chunk
        if len(body) > limit:
            return None
    return bytes(body)


def _clean_short_str(value: Any) -> str | None:
    if not isinstance(value, str):
        return None
    text = " ".join(value.split())
    return text[:_MAX_META_LEN] if text else None


def parse_statusline_payload(payload: dict[str, Any], *, now: str | None = None) -> tuple[dict[str, dict[str, Any]], dict[str, str]]:
    """Extract sanitized rate-limit windows and optional metadata from a statusline JSON payload."""
    seen_at = now or datetime.now(UTC).isoformat()
    meta: dict[str, str] = {}
    if host := _clean_short_str(payload.get("host")):
        meta["host"] = host
    if version := _clean_short_str(payload.get("version") or payload.get("claude_code_version")):
        meta["claude_code_version"] = version
    raw_model = payload.get("model")
    if isinstance(raw_model, dict):
        model_label = _clean_short_str(raw_model.get("id") or raw_model.get("display_name"))
    else:
        model_label = _clean_short_str(raw_model)
    if model_label:
        meta["model"] = model_label

    rate_limits = payload.get("rate_limits")
    if not isinstance(rate_limits, dict):
        return {}, meta

    windows: dict[str, dict[str, Any]] = {}
    for name, raw_window in rate_limits.items():
        if len(windows) >= _MAX_STATUSLINE_WINDOWS:
            break
        if not isinstance(name, str) or not _WINDOW_KEY_RE.match(name) or not isinstance(raw_window, dict):
            continue
        if "used_percentage" in raw_window and raw_window["used_percentage"] is not None:
            utilization = _clean_used_percentage(raw_window["used_percentage"])
        elif "utilization" in raw_window and raw_window["utilization"] is not None:
            utilization = _clean_utilization(raw_window["utilization"])
        else:
            utilization = None
        if utilization is None:
            continue
        resets_at = _clean_resets_at(raw_window.get("resets_at") if "resets_at" in raw_window else raw_window.get("resetsAt"))
        entry: dict[str, Any] = {
            "utilization": utilization,
            "resets_at": resets_at,
            "seen_at": seen_at,
        }
        if "host" in meta:
            entry["host"] = meta["host"]
        windows[name] = entry
    return windows, meta


def _clean_nonneg_int(value: Any, *, limit: int = _MAX_BUCKET_TOKENS) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int):
        return None
    if value < 0 or value > limit:
        return None
    return value


def parse_token_buckets(payload: dict[str, Any], *, now: datetime | None = None) -> tuple[str, str, list[tuple[datetime, int, int]]]:
    """Extract sanitized hourly ``(bucket_start, tok_in, tok_out)`` tuples from a statusline POST."""
    raw_buckets = payload.get("token_buckets")
    if not isinstance(raw_buckets, list) or not raw_buckets:
        return "", "", []
    now_dt = now or datetime.now(UTC)
    host = _clean_short_str(payload.get("host")) or "unknown"
    session_id = _clean_short_str(payload.get("session_id")) or "default"
    by_hour: dict[datetime, tuple[int, int]] = {}
    for item in raw_buckets[:_MAX_TOKEN_BUCKETS_PER_POST]:
        if not isinstance(item, dict):
            continue
        parsed_ts = _parse_iso_utc(item.get("bucket_start"))
        if parsed_ts is None:
            continue
        bucket_start = parsed_ts.replace(minute=0, second=0, microsecond=0)
        if now_dt - bucket_start > _TOKEN_BUCKET_MAX_AGE or bucket_start - now_dt > _TOKEN_BUCKET_MAX_FUTURE:
            continue
        tok_in = _clean_nonneg_int(item.get("tok_in", 0))
        tok_out = _clean_nonneg_int(item.get("tok_out", 0))
        if tok_in is None or tok_out is None or (tok_in == 0 and tok_out == 0):
            continue
        prev = by_hour.get(bucket_start)
        if prev is None:
            by_hour[bucket_start] = (tok_in, tok_out)
        else:
            by_hour[bucket_start] = (max(prev[0], tok_in), max(prev[1], tok_out))
    return host, session_id, [(ts, ti, to) for ts, (ti, to) in sorted(by_hour.items())]


async def upsert_token_buckets(host: str, session_id: str, buckets: list[tuple[datetime, int, int]]) -> int:
    """Idempotently upsert hourly non-cached token totals per ``(host, session_id, bucket_start)``."""
    if not buckets:
        return 0
    now = datetime.now(UTC)
    rows = [
        {"host": host, "session_id": session_id, "bucket_start": bucket_start, "tok_in": tok_in, "tok_out": tok_out, "updated_at": now}
        for bucket_start, tok_in, tok_out in buckets
    ]
    async with db.SessionLocal() as session:
        dialect = session.bind.dialect.name
        if dialect == "postgresql":
            insert = postgresql.insert
            max_fn = func.greatest
        else:
            insert = sqlite.insert
            max_fn = func.max
        stmt = insert(ClaudeCodeTokenUsage).values(rows)
        stmt = stmt.on_conflict_do_update(
            index_elements=[ClaudeCodeTokenUsage.host, ClaudeCodeTokenUsage.session_id, ClaudeCodeTokenUsage.bucket_start],
            set_={
                "tok_in": max_fn(ClaudeCodeTokenUsage.tok_in, stmt.excluded.tok_in),
                "tok_out": max_fn(ClaudeCodeTokenUsage.tok_out, stmt.excluded.tok_out),
                "updated_at": stmt.excluded.updated_at,
            },
        )
        await session.execute(stmt)
        await session.commit()
    return len(rows)


async def record_statusline(payload: dict[str, Any], *, now: str | None = None) -> tuple[bool, str | None, dict[str, Any] | None]:
    """Merge valid statusline ``rate_limits`` windows into memory and the ``settings`` table.

    Payloads without usable ``rate_limits`` (e.g. a freshly opened Claude Code
    session before its first API response) or whose windows are all older than
    the stored ones are ignored without overwriting the saved snapshot.
    """
    now_dt = _parse_iso_utc(now) if now is not None else datetime.now(UTC)
    if now_dt is None:
        now_dt = datetime.now(UTC)
    seen_at = now or now_dt.isoformat()
    windows, meta = parse_statusline_payload(payload, now=seen_at)
    if not windows:
        return False, "no_rate_limits", dict(_statusline) or None

    async with _get_statusline_lock():
        merged_windows = _prune_statusline_windows(_statusline.get("windows"), now_dt)
        fresh = {name: w for name, w in windows.items() if not _is_expired(w, now_dt) and not _is_stale(w, merged_windows.get(name))}
        if not fresh:
            return False, "stale", dict(_statusline) or None
        finished_week = _finished_week(fresh.get("seven_day"), (_statusline.get("windows") or {}).get("seven_day"))
        if finished_week is not None:
            # Saved first: if this fails the old reading stays in place and the next post tries again.
            await asyncio.shield(set_setting(PREVIOUS_WEEK_KEY, json.dumps(finished_week)))
        merged_windows.update(fresh)
        if len(merged_windows) > _MAX_STATUSLINE_WINDOWS:
            newest = sorted(
                merged_windows.items(),
                key=lambda item: str((item[1] or {}).get("seen_at") or ""),
                reverse=True,
            )[:_MAX_STATUSLINE_WINDOWS]
            merged_windows = dict(newest)
        previous_meta = {k: _statusline[k] for k in _STATUSLINE_META_KEYS if k in _statusline}
        updated: dict[str, Any] = {**previous_meta, **meta, "seen_at": seen_at, "windows": merged_windows}
        await asyncio.shield(set_setting(STATUSLINE_KEY, json.dumps(updated)))
        _statusline.clear()
        _statusline.update(updated)
        return True, None, dict(_statusline)


@router.post("/claude-code/statusline")
async def ingest_statusline(request: Request) -> JSONResponse:
    """Ingest Claude Code's ``statusLine`` stdin JSON (rate limits and/or hourly token buckets)."""
    raw = await _read_capped(request, _MAX_STATUSLINE_BODY_BYTES)
    if raw is None:
        return JSONResponse(status_code=status.HTTP_413_CONTENT_TOO_LARGE, content={"error": "Statusline payload too large"})
    try:
        payload = json.loads(raw)
    except ValueError, RecursionError:
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": "Expected a JSON object"})
    if not isinstance(payload, dict):
        return JSONResponse(status_code=status.HTTP_400_BAD_REQUEST, content={"error": "Expected a JSON object"})
    host, session_id, buckets = parse_token_buckets(payload)
    try:
        recorded, reason, snapshot = await record_statusline(payload)
    except Exception as exception:  # noqa: BLE001
        LOGGER.warning("Saving the Claude Code statusline failed: %s", exception)
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"error": "Failed to persist statusline reading"})

    buckets_recorded = 0
    buckets_error = False
    if buckets:
        try:
            buckets_recorded = await asyncio.shield(upsert_token_buckets(host, session_id, buckets))
        except Exception as exception:  # noqa: BLE001
            LOGGER.warning("Saving Claude Code token buckets failed: %s", exception)
            buckets_error = True

    if buckets_error and not recorded:
        return JSONResponse(status_code=status.HTTP_503_SERVICE_UNAVAILABLE, content={"error": "Failed to persist token buckets"})
    if not recorded and not buckets_recorded:
        return JSONResponse(status_code=status.HTTP_200_OK, content={"recorded": False, "reason": reason})
    body: dict[str, Any] = {"recorded": True}
    if snapshot is not None:
        body["statusline"] = snapshot
    if buckets_recorded:
        body["buckets_recorded"] = buckets_recorded
    if buckets_error:
        body["buckets_error"] = True
    return JSONResponse(status_code=status.HTTP_200_OK, content=body)


def _rate_limit_json(info: RateLimitInfo, seen_at: str) -> dict[str, Any]:
    windows = {}
    for name, window in ((info.raw or {}).get("unifiedWindows") or {}).items():
        if isinstance(window, dict):
            windows[name] = {
                "status": window.get("status"),
                "utilization": window.get("utilization"),
                "resets_at": _iso(window.get("resetsAt")),
            }
    return {
        "status": info.status,
        "type": info.rate_limit_type,
        "resets_at": _iso(info.resets_at),
        "utilization": info.utilization,
        "overage_status": info.overage_status,
        "windows": windows,
        "seen_at": seen_at,
    }


async def _remember(*, request_id: str, model: str, outcome: Outcome, http_status: int, error: str | None) -> None:
    """Record the run's outcome for ``/status`` and the dashboard (best effort)."""
    now = datetime.now(UTC).isoformat()
    _status["updated_at"] = now
    if outcome.init:
        _status["api_key_source"] = outcome.init.get("apiKeySource")
        _status["claude_code_version"] = outcome.init.get("claude_code_version")
    ok = http_status < 400
    _status["last_request"] = {
        "at": now,
        "request_id": request_id,
        "model": outcome.model or model,
        "ok": ok,
        "http_status": http_status,
        "error": error,
    }
    if ok:
        _status["last_success_at"] = now
    if outcome.rate_limit is not None:
        _status["rate_limit"] = _rate_limit_json(outcome.rate_limit, now)
    try:
        await asyncio.shield(set_setting(STATUS_KEY, json.dumps(_status)))
    except Exception as exception:  # noqa: BLE001
        LOGGER.warning("Saving the Claude Code status failed: %s", exception)


async def startup() -> None:
    """Create the CLI's config directory and reload the last saved status and statusline."""
    (config_dir() / "cwd").mkdir(parents=True, exist_ok=True)
    for key, target, label in (
        (STATUS_KEY, _status, "status"),
        (STATUSLINE_KEY, _statusline, "statusline"),
    ):
        try:
            saved = await get_setting(key)
            if saved is not None:
                loaded = json.loads(saved.value)
                if isinstance(loaded, dict):
                    target.update(loaded)
        except Exception as exception:  # noqa: BLE001
            LOGGER.warning("Loading the Claude Code %s failed: %s", label, exception)
    if _statusline:
        pruned = _prune_statusline_windows(_statusline.get("windows"), datetime.now(UTC))
        if pruned:
            _statusline["windows"] = pruned
        else:
            _statusline.clear()
    try:
        cutoff = datetime.now(UTC) - _TOKEN_USAGE_RETENTION
        async with db.SessionLocal() as session:
            await session.execute(delete(ClaudeCodeTokenUsage).where(ClaudeCodeTokenUsage.bucket_start < cutoff))
            await session.commit()
    except Exception as exception:  # noqa: BLE001
        LOGGER.debug("Pruning old Claude Code token buckets skipped: %s", exception)
    token = await get_token()
    LOGGER.info(
        "anthropic via Claude Code: CLI %s (%s), config dir %s, max concurrency %d, token: %s",
        cli_version(),
        cli_path() or "bundled",
        config_dir(),
        max_concurrency(),
        f"{token.source} ({token.masked})" if token.value else "none saved",
    )


async def status_report() -> dict[str, Any]:
    """The ``claude_code`` block of ``/status``."""
    token = await get_token()
    return {
        "token": {
            "saved": token.value is not None,
            "source": token.source,
            "masked": token.masked,
            "saved_at": token.saved_at.isoformat() if token.saved_at else None,
        },
        "cli_version": cli_version(),
        "cli_path": cli_path() or "bundled",
        "config_dir": str(config_dir()),
        "max_concurrency": _concurrency.limit or max_concurrency(),
        "in_flight": _concurrency.in_flight,
        "waiting": _concurrency.waiting,
        "api_key_source": _status.get("api_key_source"),
        "last_request": _status.get("last_request"),
        "last_success_at": _status.get("last_success_at"),
        "rate_limit": _status.get("rate_limit"),
        "statusline": _statusline or None,
    }


# --- The chat handler ------------------------------------------------------------


@dataclass
class _StreamState:
    """Turns the CLI's raw API stream events into OpenAI chunks."""

    request_id: str
    model: str
    created: int
    forward_text: bool
    sent_role: bool = False
    text: list[str] = field(default_factory=list)
    stop_reason: str | None = None

    def chunk(self, delta: dict[str, Any], finish: str | None = None) -> bytes:
        if not self.sent_role and delta:
            delta = {"role": "assistant", **delta}
            self.sent_role = True
        return build_openai_stream_chunk(request_id=self.request_id, model=self.model, delta=delta, finish_reason=finish, created=self.created)

    def convert(self, message: Any) -> list[bytes]:
        if not isinstance(message, StreamEvent) or message.parent_tool_use_id is not None:
            return []
        event = message.event
        kind = event.get("type")
        if kind == "message_start":
            self.model = (event.get("message") or {}).get("model") or self.model
        elif kind == "content_block_delta":
            delta = event.get("delta") or {}
            if delta.get("type") == "text_delta" and self.forward_text and delta.get("text"):
                self.text.append(delta["text"])
                return [self.chunk({"content": delta["text"]})]
            if delta.get("type") == "thinking_delta" and delta.get("thinking"):
                return [self.chunk({"reasoning_content": delta["thinking"]})]
        elif kind == "message_delta":
            self.stop_reason = (event.get("delta") or {}).get("stop_reason") or self.stop_reason
        return []


def _retry_headers(failure: Failure) -> dict[str, str] | None:
    if failure.http_status == status.HTTP_429_TOO_MANY_REQUESTS and failure.retry_after is not None:
        return {"retry-after": str(max(1, round(failure.retry_after)))}
    return None


async def _wait_before_retry(attempt: int, failure: Failure, model: str) -> None:
    delay = compute_delay(attempt, None if failure.retry_after is None else str(failure.retry_after))
    LOGGER.warning(
        "Retry %d/%d for %s/%s after %.1fs (status=%d): %s", attempt + 1, MAX_RETRIES, PROVIDER, model, delay, failure.http_status, failure.detail
    )
    await asyncio.sleep(delay)


async def handle_chat(
    *,
    request_id: str,
    started: float,
    incoming_payload: dict[str, Any],
    trace_payload: dict[str, Any],
    upstream_model: str,
    stream: bool,
    idempotency_key: str | None = None,
) -> JSONResponse | StreamingResponse:
    """Answer one ``anthropic/<model>`` chat request through Claude Code."""

    def latency_ms() -> int:
        return round((time.perf_counter() - started) * 1000)

    async def trace(*, status_code: int | None, response: dict[str, Any] | None, error: str | None = None) -> None:
        await record_trace(
            request_id=request_id,
            provider=PROVIDER,
            model=upstream_model,
            status_code=status_code,
            latency_ms=latency_ms(),
            request_payload=trace_payload,
            response_payload=response,
            error=error,
            idempotency_key=idempotency_key,
        )

    async def fail(failure: Failure, outcome: Outcome | None) -> JSONResponse:
        upstream = outcome.result.api_error_status if outcome is not None and outcome.result is not None else None
        await trace(status_code=upstream if outcome is not None else failure.http_status, response=None, error=failure.detail)
        if outcome is not None:
            await _remember(request_id=request_id, model=upstream_model, outcome=outcome, http_status=failure.http_status, error=failure.message)
        return error_response(failure.http_status, failure.message, request_id, extra_headers=_retry_headers(failure))

    token = await get_token()
    if not token.value:
        return await fail(Failure(status.HTTP_503_SERVICE_UNAVAILABLE, f"Provider {PROVIDER!r} is not configured", NO_TOKEN_DETAIL), None)
    try:
        prompt, options = build_query(incoming_payload, model=upstream_model, stream=stream, token=token.value)
    except RequestError as exception:
        return await fail(Failure(status.HTTP_400_BAD_REQUEST, str(exception), str(exception)), None)
    created = int(time.time())

    if not stream:
        for attempt in range(MAX_RETRIES + 1):
            outcome = await _Run(prompt, options).run_to_end()
            failure = classify(outcome)
            if failure is None or not failure.retryable or attempt == MAX_RETRIES:
                break
            await _wait_before_retry(attempt, failure, upstream_model)
        if failure is not None:
            return await fail(failure, outcome)
        response_payload = build_completion(request_id=request_id, model=upstream_model, outcome=outcome, created=created, effort=options.effort)
        await trace(status_code=status.HTTP_200_OK, response=response_payload)
        await _remember(request_id=request_id, model=upstream_model, outcome=outcome, http_status=status.HTTP_200_OK, error=None)
        return JSONResponse(content=response_payload, status_code=status.HTTP_200_OK, headers={"x-request-id": request_id})

    # Streaming: read until the first content chunk before answering, so a
    # failure that comes first (auth, rate limit, unknown model) still gets a
    # proper status code and can be retried.
    include_usage = bool((incoming_payload.get("stream_options") or {}).get("include_usage"))
    for attempt in range(MAX_RETRIES + 1):
        state = _StreamState(request_id=request_id, model=upstream_model, created=created, forward_text=options.output_format is None)
        run = _Run(prompt, options)
        run.start()
        pending: list[bytes] = []
        try:
            while not pending and (message := await run.next()) is not None:
                pending.extend(state.convert(message))
        except BaseException:
            await run.close()
            raise
        if pending:
            break
        failure = classify(run.outcome)
        if failure is None or not failure.retryable or attempt == MAX_RETRIES:
            break
        await run.close()
        await _wait_before_retry(attempt, failure, upstream_model)
    if not pending and failure is not None:
        await run.close()
        return await fail(failure, run.outcome)

    async def body() -> AsyncIterator[bytes]:
        try:
            for chunk in pending:
                yield chunk
            while (message := await run.next()) is not None:
                for chunk in state.convert(message):
                    yield chunk
            outcome = run.outcome
            failure = classify(outcome)
            if failure is not None:
                # Mid-stream: the status line has gone, so end with an error event.
                await trace(status_code=None, response=None, error=failure.detail)
                await _remember(request_id=request_id, model=upstream_model, outcome=outcome, http_status=failure.http_status, error=failure.message)
                yield f"data: {json.dumps({'error': {'message': failure.message, 'type': 'llmproxy_error', 'request_id': request_id}})}\n\n".encode()
                return
            if state.text:
                text = "".join(state.text)
            else:
                # Nothing streamed as text: structured output, or no stream events.
                text = answer_text(outcome)
                if text:
                    yield state.chunk({"content": text})
            response_payload = build_completion(
                request_id=request_id,
                model=upstream_model,
                outcome=outcome,
                created=created,
                effort=options.effort,
                text=text,
                stop_reason=state.stop_reason,
            )
            await trace(status_code=status.HTTP_200_OK, response=response_payload)
            await _remember(request_id=request_id, model=upstream_model, outcome=outcome, http_status=status.HTTP_200_OK, error=None)
            yield state.chunk({}, finish=response_payload["choices"][0]["finish_reason"])
            if include_usage and response_payload.get("usage"):
                yield build_openai_usage_chunk(request_id=request_id, model=state.model, usage=response_payload["usage"], created=created)
            yield build_openai_done_chunk()
        finally:
            await run.close()

    return StreamingResponse(body(), status_code=status.HTTP_200_OK, media_type="text/event-stream", headers={"x-request-id": request_id})
