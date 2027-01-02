"""anthropic via Claude Code (llmproxy/claude_code.py): request translation, outcomes, the chat handler, settings."""

import ast
import asyncio
import json
import time
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import pytest_asyncio
from claude_agent_sdk import (
    AssistantMessage,
    CLINotFoundError,
    RateLimitEvent,
    RateLimitInfo,
    ResultError,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ThinkingBlock,
)
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from starlette.requests import Request

import llmproxy.app as app_module
import llmproxy.claude_code as cc
import llmproxy.db as db_module
import llmproxy.models as models_module
import llmproxy.settings as settings_module
from llmproxy.db import Base
from llmproxy.schemas import ChatCompletionRequest
from llmproxy.validation import validate_provider

MODEL = "claude-haiku-4-5-20251001"
TOKEN = "sk-ant-oat01-abcdefghijklmnopqrstuvwxyz-0123456789"


# --- Fakes ---------------------------------------------------------------------


def _init(api_key_source: str = "none") -> SystemMessage:
    return SystemMessage(subtype="init", data={"apiKeySource": api_key_source, "claude_code_version": "2.1.346", "model": MODEL})


def _assistant(text: str | None = None, *, thinking: str | None = None, model: str = MODEL, error: str | None = None) -> AssistantMessage:
    content = []
    if thinking is not None:
        content.append(ThinkingBlock(thinking=thinking, signature="sig"))
    if text is not None:
        content.append(TextBlock(text=text))
    return AssistantMessage(content=content, model=model, error=error)


def _usage(input_tokens=100, output_tokens=40, cache_read=10, cache_write=5, thinking=30) -> dict:
    return {
        "input_tokens": input_tokens,
        "output_tokens": output_tokens,
        "cache_read_input_tokens": cache_read,
        "cache_creation_input_tokens": cache_write,
        "output_tokens_details": {"thinking_tokens": thinking},
    }


def _result(
    result: str | None = "ok",
    *,
    is_error: bool = False,
    api_error_status: int | None = None,
    terminal_reason: str = "completed",
    subtype: str = "success",
    stop_reason: str | None = "end_turn",
    structured_output=None,
    usage: dict | None = None,
) -> ResultMessage:
    return ResultMessage(
        subtype=subtype,
        duration_ms=10,
        duration_api_ms=8,
        is_error=is_error,
        num_turns=1,
        session_id="session-1",
        stop_reason=stop_reason,
        total_cost_usd=0.0012,
        usage=_usage() if usage is None else usage,
        result=result,
        structured_output=structured_output,
        api_error_status=api_error_status,
        terminal_reason=terminal_reason,
    )


def _rate_limit(status: str = "allowed", resets_in: float = 3600.0) -> RateLimitEvent:
    resets_at = int(time.time() + resets_in)
    info = RateLimitInfo(
        status=status,
        resets_at=resets_at,
        rate_limit_type="five_hour",
        raw={"unifiedWindows": {"five_hour": {"status": status, "utilization": 0.42, "resetsAt": resets_at}}},
    )
    return RateLimitEvent(rate_limit_info=info, uuid="u", session_id="session-1")


def _event(event: dict) -> StreamEvent:
    return StreamEvent(uuid="u", session_id="session-1", event=event)


def _text_delta(text: str) -> StreamEvent:
    return _event({"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text}})


def _success_run(text: str = "ok") -> list:
    return [_init(), _assistant(text), _rate_limit(), _result(text)]


class FakeCLI:
    """Stands in for ``claude_code.run_query``: each call plays the next scripted run.

    A run is a list of messages; an exception in it is raised at that point.
    """

    def __init__(self, *runs: list) -> None:
        self.runs = list(runs)
        self.calls: list[tuple[str, object]] = []

    async def __call__(self, prompt, options):
        self.calls.append((prompt, options))
        for item in self.runs.pop(0):
            if isinstance(item, BaseException):
                raise item
            if callable(item):
                await item()
                continue
            yield item


async def _receive() -> dict:
    return {"type": "http.request", "body": b"", "more_body": False}


def _request(path: str = "/v1/chat/completions") -> Request:
    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": "POST",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": [],
        "client": ("testclient", 1),
        "server": ("testserver", 80),
        "app": SimpleNamespace(state=SimpleNamespace(http_client=None)),
    }
    return Request(scope, receive=_receive)


async def _chat(stream: bool = False, model: str = f"anthropic/{MODEL}", **body):
    body.setdefault("messages", [{"role": "user", "content": "hi"}])
    payload = ChatCompletionRequest(model=model, stream=stream, cache=False, **body)
    return await app_module.chat_completions(_request(), payload)


async def _sse(response) -> list:
    """The SSE ``data:`` payloads of a streaming response, decoded (``[DONE]`` kept as a string)."""
    events = []
    async for chunk in response.body_iterator:
        text = chunk.decode() if isinstance(chunk, bytes) else chunk
        for line in text.split("\n"):
            if line.startswith("data: "):
                data = line[len("data: ") :]
                events.append(data if data == "[DONE]" else json.loads(data))
    return events


@pytest.fixture
def store(monkeypatch):
    """An in-memory settings store in place of the database."""
    values: dict[str, str] = {}

    async def fake_get_cached(key, *, ttl_s):  # noqa: ARG001
        return settings_module.SettingValue(values[key], None) if key in values else None

    async def fake_get_setting(key):
        return settings_module.SettingValue(values[key], None) if key in values else None

    async def fake_set_setting(key, value):
        values[key] = value

    monkeypatch.setattr(cc, "get_cached", fake_get_cached)
    monkeypatch.setattr(cc, "get_setting", fake_get_setting)
    monkeypatch.setattr(cc, "set_setting", fake_set_setting)
    return values


@pytest.fixture
def traces(monkeypatch):
    recorded: list[dict] = []

    async def fake_record_trace(**kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(cc, "record_trace", fake_record_trace)
    monkeypatch.setattr(app_module, "record_trace", fake_record_trace)
    return recorded


@pytest.fixture
def env(monkeypatch, tmp_path, store, traces):  # noqa: ARG001
    """A token in the environment, a temporary config dir, fresh adapter state, no real sleeps."""
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", TOKEN)
    monkeypatch.setenv("CLAUDE_CODE_CONFIG_DIR", str(tmp_path / "claude"))
    for name in ("CLAUDE_CODE_CLI_PATH", "CLAUDE_CODE_MAX_CONCURRENCY", "LLM_PROXY_TIMEOUT_S", "ANTHROPIC_BASE_URL", "CLAUDE_CODE_CONTEXT_NOTE"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cc, "_concurrency", cc._Concurrency())
    monkeypatch.setattr(cc, "_status", {})
    monkeypatch.setattr(cc, "_statusline", {})
    waits: list[tuple[int, int]] = []

    async def fake_wait_before_retry(attempt, failure, model):  # noqa: ARG001
        waits.append((attempt, failure.http_status))

    monkeypatch.setattr(cc, "_wait_before_retry", fake_wait_before_retry)
    return SimpleNamespace(tmp_path=tmp_path, waits=waits, store=store, traces=traces)


def _install(monkeypatch, *runs: list) -> FakeCLI:
    fake = FakeCLI(*runs)
    monkeypatch.setattr(cc, "run_query", fake)
    return fake


# --- Prompt building -------------------------------------------------------------


def test_single_user_message_is_the_prompt():
    prompt = cc.build_prompt([{"role": "user", "content": "Hello"}])
    assert prompt == cc.Prompt(system=None, text="Hello")


def test_system_and_developer_messages_become_the_system_prompt():
    prompt = cc.build_prompt(
        [
            {"role": "system", "content": "Be terse."},
            {"role": "developer", "content": [{"type": "text", "text": "Answer in French."}]},
            {"role": "user", "content": "Hello"},
        ]
    )
    assert prompt.system == "Be terse.\n\nAnswer in French."
    assert prompt.text == "Hello"


def test_earlier_turns_are_flattened_into_a_transcript():
    prompt = cc.build_prompt(
        [
            {"role": "user", "content": "My name is Ada."},
            {"role": "assistant", "content": "Hi Ada."},
            {"role": "tool", "content": "42", "tool_call_id": "t1"},
            {"role": "user", "content": "What is my name?"},
        ]
    )
    assert prompt.text == (
        f"{cc.TRANSCRIPT_INTRO}\n\n<conversation>\n[user]\nMy name is Ada.\n\n[assistant]\nHi Ada.\n\n[tool result]\n42\n</conversation>\n\n"
        "[user]\nWhat is my name?"
    )


def test_image_parts_are_skipped():
    prompt = cc.build_prompt(
        [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}}, {"type": "text", "text": "Describe it"}]}]
    )
    assert prompt.text == "Describe it"


@pytest.mark.parametrize(
    "messages",
    [
        [],
        [{"role": "system", "content": "only a system prompt"}],
        [{"role": "user", "content": "hi"}, {"role": "assistant", "content": "prefill"}],
        [{"role": "user", "content": [{"type": "image_url", "image_url": {"url": "data:,"}}]}],
    ],
)
def test_prompt_must_end_with_a_user_message(messages):
    with pytest.raises(cc.RequestError):
        cc.build_prompt(messages)


# --- Options -------------------------------------------------------------------


def test_build_query_matches_the_plain_cli_call(env):
    prompt, options = cc.build_query({"messages": [{"role": "user", "content": "hi"}]}, model=MODEL, stream=False, token=TOKEN)
    assert prompt == "hi"
    assert options.model == MODEL
    assert options.system_prompt == cc.DEFAULT_CONTEXT_NOTE  # never Claude Code's own prompt
    assert options.tools == []
    assert options.max_turns == 1
    assert options.setting_sources == []
    assert options.verbatim_prompts is True
    assert options.extra_args == {"no-session-persistence": None}
    assert options.include_partial_messages is False
    assert options.effort is None and options.thinking is None and options.output_format is None
    assert options.cli_path is None
    workdir = env.tmp_path / "claude" / "cwd"
    assert options.cwd == str(workdir) and workdir.is_dir()


def test_env_carries_the_token_and_hides_the_proxy_credentials(env, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-real")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://api.anthropic.com/v1")
    _, options = cc.build_query({"messages": [{"role": "user", "content": "hi"}], "max_tokens": 512}, model=MODEL, stream=True, token=TOKEN)
    assert options.env["CLAUDE_CODE_OAUTH_TOKEN"] == TOKEN
    assert options.env["ANTHROPIC_API_KEY"] == ""
    assert options.env["ANTHROPIC_AUTH_TOKEN"] == ""
    assert options.env["ANTHROPIC_BASE_URL"] == ""
    assert options.env["CLAUDE_CONFIG_DIR"] == str(env.tmp_path / "claude")
    assert options.env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] == "1"
    assert options.env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "512"
    assert options.include_partial_messages is True


def test_base_url_left_alone_when_unset(env):
    env_vars = cc.build_env(TOKEN)
    assert "ANTHROPIC_BASE_URL" not in env_vars
    assert "CLAUDE_CODE_MAX_OUTPUT_TOKENS" not in env_vars


def test_context_note_follows_the_client_system_prompt(env):
    messages = [{"role": "system", "content": "Be terse."}, {"role": "user", "content": "hi"}]
    _, options = cc.build_query({"messages": messages}, model=MODEL, stream=False, token=TOKEN)
    assert options.system_prompt == f"Be terse.\n\n{cc.DEFAULT_CONTEXT_NOTE}"


def test_context_note_can_be_replaced_or_turned_off(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CONTEXT_NOTE", "  You are a chat model.  ")
    _, options = cc.build_query({"messages": [{"role": "user", "content": "hi"}]}, model=MODEL, stream=False, token=TOKEN)
    assert options.system_prompt == "You are a chat model."

    for off in ("", "   "):
        monkeypatch.setenv("CLAUDE_CODE_CONTEXT_NOTE", off)
        _, options = cc.build_query({"messages": [{"role": "user", "content": "hi"}]}, model=MODEL, stream=False, token=TOKEN)
        assert options.system_prompt is None  # --system-prompt ""
    messages = [{"role": "system", "content": "Be terse."}, {"role": "user", "content": "hi"}]
    _, options = cc.build_query({"messages": messages}, model=MODEL, stream=False, token=TOKEN)
    assert options.system_prompt == "Be terse."


@pytest.mark.parametrize("value", [None, "", "   "])
def test_default_config_dir_is_outside_the_checkout(monkeypatch, value):
    """The CLI tells the model whether its working directory is a git repository. Unset, empty
    and whitespace-only all mean the default (not a space-named directory under the cwd)."""
    if value is None:
        monkeypatch.delenv("CLAUDE_CODE_CONFIG_DIR", raising=False)
    else:
        monkeypatch.setenv("CLAUDE_CODE_CONFIG_DIR", value)
    assert cc.config_dir() == Path("~/.local/state/llmproxy/claude").expanduser().resolve()
    assert Path(__file__).resolve().parents[1] not in cc.config_dir().parents


def test_cli_path_override(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_CLI_PATH", "/usr/local/bin/claude")
    _, options = cc.build_query({"messages": [{"role": "user", "content": "hi"}]}, model=MODEL, stream=False, token=TOKEN)
    assert options.cli_path == "/usr/local/bin/claude"


@pytest.mark.parametrize(
    ("payload", "expected"),
    [
        ({"reasoning_effort": "minimal"}, "low"),
        ({"reasoning_effort": "XHIGH"}, "xhigh"),
        ({"reasoning": {"effort": "max"}}, "max"),
        ({}, None),
    ],
)
def test_effort_mapping(payload, expected):
    assert cc._effort(payload) == expected


def test_unknown_effort_is_rejected():
    with pytest.raises(cc.RequestError):
        cc._effort({"reasoning_effort": "extreme"})


@pytest.mark.parametrize(
    ("reasoning", "expected"),
    [
        ({"enabled": False}, {"type": "disabled"}),
        ({"enabled": True, "budget": 4096}, {"type": "enabled", "budget_tokens": 4096}),
        ({"max_tokens": 2048}, {"type": "enabled", "budget_tokens": 2048}),
        ({"enabled": True}, {"type": "adaptive"}),
        ({"effort": "high"}, None),
        (None, None),
    ],
)
def test_thinking_mapping(reasoning, expected):
    assert cc._thinking({"reasoning": reasoning} if reasoning is not None else {}) == expected


def test_response_format_mapping():
    schema = {"type": "object", "properties": {"a": {"type": "integer"}}}
    assert cc._output_format({"response_format": {"type": "json_schema", "json_schema": {"name": "x", "schema": schema}}}) == {
        "type": "json_schema",
        "schema": schema,
    }
    assert cc._output_format({"response_format": {"type": "json_object"}}) == {"type": "json_schema", "schema": {"type": "object"}}
    assert cc._output_format({"response_format": {"type": "text"}}) is None
    assert cc._output_format({}) is None
    with pytest.raises(cc.RequestError):
        cc._output_format({"response_format": {"type": "json_schema", "json_schema": {"name": "x"}}})
    with pytest.raises(cc.RequestError):
        cc._output_format({"response_format": {"type": "grammar"}})


@pytest.mark.parametrize("payload", [{"tools": [{"type": "function", "function": {"name": "f"}}]}, {"functions": [{"name": "f"}]}, {"n": 2}])
def test_unsupported_requests_are_rejected(payload):
    with pytest.raises(cc.RequestError):
        cc.check_supported(payload)


def test_sampling_parameters_are_ignored():
    cc.check_supported({"temperature": 0.2, "top_p": 0.9, "stop": ["x"], "seed": 1, "tool_choice": "none", "n": 1})


# --- Usage and outcomes ------------------------------------------------------------


def test_usage_in_the_dashboard_shape():
    assert cc.usage_to_openai(_usage(input_tokens=100, output_tokens=40, cache_read=10, cache_write=5, thinking=30)) == {
        "prompt_tokens": 115,
        "completion_tokens": 10,
        "total_tokens": 155,
        "prompt_tokens_details": {"cached_tokens": 10, "cache_write_tokens": 5},
        "completion_tokens_details": {"reasoning_tokens": 30},
    }
    assert cc.usage_to_openai(None) is None


def _outcome(*messages, exception=None) -> cc.Outcome:
    outcome = cc.Outcome()
    for message in messages:
        outcome.absorb(message)
    outcome.exception = exception
    return outcome


def test_classify_success_and_truncation():
    assert cc.classify(_outcome(_init(), _assistant("ok"), _result("ok"))) is None
    truncated = _outcome(
        _assistant("first part"),
        _assistant("API Error: Claude's response exceeded the 20 output token maximum.", model=cc.SYNTHETIC_MODEL, error="max_output_tokens"),
        _result("API Error: ...", is_error=True, terminal_reason="api_error", stop_reason="stop_sequence"),
    )
    assert cc.classify(truncated) is None
    assert cc.is_truncated(truncated)
    assert cc.finish_reason(truncated) == "length"
    assert cc.answer_text(truncated) == "first part"


def test_classify_auth_failure():
    failure = cc.classify(
        _outcome(
            _assistant("Failed to authenticate. API Error: 401", model=cc.SYNTHETIC_MODEL, error="authentication_failed"),
            _result(
                "Failed to authenticate. API Error: 401 OAuth access token is invalid.",
                is_error=True,
                api_error_status=401,
                terminal_reason="api_error",
            ),
        )
    )
    assert failure.http_status == 502
    assert "dashboard" in failure.message
    assert not failure.retryable


def test_classify_rate_limit_far_and_near():
    now = time.time()
    far = cc.classify(
        _outcome(_rate_limit("rejected", resets_in=3600), _result("limit reached", is_error=True, api_error_status=429, terminal_reason="api_error")),
        now=now,
    )
    assert far.http_status == 429 and not far.retryable and 3500 < far.retry_after <= 3600
    near = cc.classify(
        _outcome(_rate_limit("rejected", resets_in=20), _result("limit reached", is_error=True, api_error_status=429, terminal_reason="api_error")),
        now=now,
    )
    assert near.http_status == 429 and near.retryable


def test_classify_client_errors_pass_through():
    failure = cc.classify(
        _outcome(
            _assistant("There's an issue with the selected model", model=cc.SYNTHETIC_MODEL),
            _result("There's an issue with the selected model (x).", is_error=True, api_error_status=404, terminal_reason="api_error"),
        )
    )
    assert failure.http_status == 404 and not failure.retryable
    assert failure.message == "Claude Code: There's an issue with the selected model (x)."


def test_classify_server_errors_are_retryable_but_agent_errors_are_not():
    overloaded = cc.classify(_outcome(_result("Overloaded", is_error=True, api_error_status=529, terminal_reason="api_error")))
    assert overloaded.http_status == 502 and overloaded.retryable
    max_turns = cc.classify(_outcome(_result(None, is_error=True, subtype="error_max_turns", terminal_reason="max_turns")))
    assert max_turns.http_status == 502 and not max_turns.retryable


def test_classify_exceptions_without_a_result():
    assert cc.classify(_outcome(exception=TimeoutError())).http_status == 504
    not_found = cc.classify(_outcome(exception=CLINotFoundError("Claude Code not found")))
    assert not_found.http_status == 502 and not not_found.retryable
    crashed = cc.classify(_outcome(exception=RuntimeError("boom")))
    assert crashed.http_status == 502 and crashed.retryable and "boom" in crashed.detail


# --- Non-streaming requests ----------------------------------------------------------


@pytest.mark.asyncio
async def test_chat_completion(env, monkeypatch):
    fake = _install(monkeypatch, [_init(), _assistant("Hello there", thinking=""), _rate_limit(), _result("Hello there")])
    response = await _chat(messages=[{"role": "system", "content": "Be nice."}, {"role": "user", "content": "hi"}])
    body = json.loads(response.body)

    assert response.status_code == 200
    assert body["object"] == "chat.completion"
    assert body["model"] == MODEL
    assert body["choices"][0]["message"] == {"role": "assistant", "content": "Hello there"}
    assert body["choices"][0]["finish_reason"] == "stop"
    assert body["usage"]["prompt_tokens"] == 115
    assert body["claude_code"]["api_key_source"] == "none"
    assert body["claude_code"]["total_cost_usd"] == 0.0012
    prompt, options = fake.calls[0]
    assert prompt == "hi" and options.system_prompt == f"Be nice.\n\n{cc.DEFAULT_CONTEXT_NOTE}"

    trace = env.traces[-1]
    assert trace["provider"] == "anthropic" and trace["model"] == MODEL and trace["status_code"] == 200
    assert trace["response_payload"]["choices"][0]["message"]["content"] == "Hello there"
    saved = json.loads(env.store[cc.STATUS_KEY])
    assert saved["last_request"]["ok"] is True
    assert saved["api_key_source"] == "none"
    assert saved["rate_limit"]["windows"]["five_hour"]["utilization"] == 0.42


@pytest.mark.asyncio
@pytest.mark.parametrize("stream", [False, True])
@pytest.mark.parametrize(("requested", "sent"), [("minimal", "low"), ("high", "high"), (None, None)])
async def test_effort_sent_is_recorded(env, monkeypatch, stream, requested, sent):
    fake = _install(monkeypatch, _success_run())
    extra = {} if requested is None else {"reasoning_effort": requested}
    response = await _chat(stream=stream, **extra)
    if stream:
        await _sse(response)

    assert fake.calls[0][1].effort == sent
    trace = env.traces[-1]
    assert trace["request_payload"].get("reasoning_effort") == requested
    assert trace["response_payload"]["claude_code"].get("effort") == sent


@pytest.mark.asyncio
async def test_structured_output_is_the_content(env, monkeypatch):
    _install(
        monkeypatch,
        [_init(), _assistant("Paris it is."), _result('{"city":"Paris"}', structured_output={"city": "Paris"}, stop_reason="tool_use")],
    )
    schema = {"type": "object", "properties": {"city": {"type": "string"}}}
    response = await _chat(response_format={"type": "json_schema", "json_schema": {"name": "c", "schema": schema}})
    body = json.loads(response.body)
    assert json.loads(body["choices"][0]["message"]["content"]) == {"city": "Paris"}
    assert body["choices"][0]["finish_reason"] == "stop"


@pytest.mark.asyncio
async def test_retries_server_errors(env, monkeypatch):
    overloaded = [_init(), _result("Overloaded", is_error=True, api_error_status=529, terminal_reason="api_error"), ResultError("error result")]
    fake = _install(monkeypatch, overloaded, _success_run("second time lucky"))
    response = await _chat()

    assert response.status_code == 200
    assert json.loads(response.body)["choices"][0]["message"]["content"] == "second time lucky"
    assert len(fake.calls) == 2
    assert env.waits == [(0, 502)]


@pytest.mark.asyncio
async def test_rate_limit_far_off_is_not_retried(env, monkeypatch):
    limited = [
        _init(),
        _rate_limit("rejected", resets_in=7200),
        _result("You've hit your limit", is_error=True, api_error_status=429, terminal_reason="api_error"),
    ]
    fake = _install(monkeypatch, limited)
    response = await _chat()

    assert response.status_code == 429
    assert 7100 <= int(response.headers["retry-after"]) <= 7200
    assert len(fake.calls) == 1
    assert env.traces[-1]["status_code"] == 429
    assert json.loads(env.store[cc.STATUS_KEY])["rate_limit"]["status"] == "rejected"


@pytest.mark.asyncio
async def test_auth_failure_points_at_the_dashboard(env, monkeypatch):
    auth = [
        _init(),
        _assistant("Failed to authenticate.", model=cc.SYNTHETIC_MODEL, error="authentication_failed"),
        _result("Failed to authenticate. API Error: 401", is_error=True, api_error_status=401, terminal_reason="api_error"),
        ResultError("error result"),
    ]
    fake = _install(monkeypatch, auth)
    response = await _chat()
    body = json.loads(response.body)

    assert response.status_code == 502
    assert "Claude Code page" in body["error"]["message"]
    assert len(fake.calls) == 1
    assert env.traces[-1]["status_code"] == 401


@pytest.mark.asyncio
async def test_cli_crash_is_retried_then_reported(env, monkeypatch):
    fake = _install(monkeypatch, [RuntimeError("boom")], [RuntimeError("boom")], [RuntimeError("boom")])
    response = await _chat()

    assert response.status_code == 502
    assert len(fake.calls) == cc.MAX_RETRIES + 1
    assert "boom" in env.traces[-1]["error"]
    assert env.traces[-1]["status_code"] is None


@pytest.mark.asyncio
async def test_timeout(env, monkeypatch):
    monkeypatch.setenv("LLM_PROXY_TIMEOUT_S", "0.05")

    async def hang():
        await asyncio.Event().wait()

    _install(monkeypatch, [_init(), hang])
    response = await _chat()
    assert response.status_code == 504


@pytest.mark.asyncio
async def test_tools_are_rejected_before_running_the_cli(env, monkeypatch):
    fake = _install(monkeypatch)
    response = await _chat(tools=[{"type": "function", "function": {"name": "f", "parameters": {}}}])

    assert response.status_code == 400
    assert fake.calls == []
    assert env.traces[-1]["status_code"] == 400


@pytest.mark.asyncio
async def test_no_token_is_503(env, monkeypatch):
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
    fake = _install(monkeypatch)
    response = await _chat()

    assert response.status_code == 503
    assert fake.calls == []
    assert env.traces[-1]["error"] == cc.NO_TOKEN_DETAIL


@pytest.mark.asyncio
async def test_saved_token_wins_over_env(env, monkeypatch):
    env.store[cc.TOKEN_KEY] = "sk-ant-oat01-saved-on-the-dashboard-000000000000"
    fake = _install(monkeypatch, _success_run())
    await _chat()
    assert fake.calls[0][1].env["CLAUDE_CODE_OAUTH_TOKEN"] == "sk-ant-oat01-saved-on-the-dashboard-000000000000"
    token = await cc.get_token()
    assert token.source == "db" and token.masked == "sk-ant-oat01-…0000"


@pytest.mark.asyncio
async def test_embeddings_are_rejected(env):
    from llmproxy.schemas import EmbeddingRequest

    response = await app_module.embeddings(_request("/v1/embeddings"), EmbeddingRequest(model=f"anthropic/{MODEL}", input="hi", cache=False))
    assert response.status_code == 400
    assert "no embeddings" in json.loads(response.body)["error"]["message"]


# --- Streaming -------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_streaming(env, monkeypatch):
    run = [
        _init(),
        _event({"type": "message_start", "message": {"model": MODEL, "usage": {}}}),
        _event({"type": "content_block_delta", "index": 0, "delta": {"type": "thinking_delta", "thinking": "Let me think."}}),
        _text_delta("Hel"),
        _text_delta("lo"),
        _event({"type": "message_delta", "delta": {"stop_reason": "end_turn"}}),
        _assistant("Hello", thinking="Let me think."),
        _rate_limit(),
        _result("Hello"),
    ]
    _install(monkeypatch, run)
    response = await _chat(stream=True, stream_options={"include_usage": True})
    assert response.status_code == 200
    assert response.headers["content-type"].startswith("text/event-stream")
    events = await _sse(response)

    deltas = [e["choices"][0]["delta"] for e in events[:-1] if isinstance(e, dict) and e["choices"]]
    assert deltas[0] == {"role": "assistant", "reasoning_content": "Let me think."}
    assert deltas[1] == {"content": "Hel"} and deltas[2] == {"content": "lo"}
    assert events[-3]["choices"][0]["finish_reason"] == "stop"
    assert events[-2]["choices"] == [] and events[-2]["usage"]["total_tokens"] == 155
    assert events[-1] == "[DONE]"

    trace = env.traces[-1]
    assert trace["status_code"] == 200
    assert trace["response_payload"]["choices"][0]["message"] == {"role": "assistant", "content": "Hello", "reasoning_content": "Let me think."}


@pytest.mark.asyncio
async def test_streaming_failure_before_content_is_a_proper_error(env, monkeypatch):
    bad_model = [
        _init(),
        _assistant("There's an issue with the selected model", model=cc.SYNTHETIC_MODEL),
        _result("There's an issue with the selected model (x).", is_error=True, api_error_status=404, terminal_reason="api_error"),
        ResultError("error result"),
    ]
    _install(monkeypatch, bad_model)
    response = await _chat(stream=True)

    assert response.status_code == 404
    assert "selected model" in json.loads(response.body)["error"]["message"]


@pytest.mark.asyncio
async def test_streaming_failure_before_content_is_retried(env, monkeypatch):
    overloaded = [_init(), _result("Overloaded", is_error=True, api_error_status=529, terminal_reason="api_error")]
    fake = _install(monkeypatch, overloaded, [_init(), _text_delta("ok"), _assistant("ok"), _result("ok")])
    response = await _chat(stream=True)
    events = await _sse(response)

    assert len(fake.calls) == 2
    assert events[0]["choices"][0]["delta"] == {"role": "assistant", "content": "ok"}
    assert events[-1] == "[DONE]"


@pytest.mark.asyncio
async def test_streaming_failure_mid_stream_ends_with_an_error_event(env, monkeypatch):
    _install(monkeypatch, [_init(), _text_delta("partial"), RuntimeError("connection lost")])
    response = await _chat(stream=True)
    events = await _sse(response)

    assert events[0]["choices"][0]["delta"]["content"] == "partial"
    assert events[-1]["error"]["message"] == "Claude Code request failed"
    assert "[DONE]" not in events
    assert env.traces[-1]["status_code"] is None
    assert "connection lost" in env.traces[-1]["error"]


@pytest.mark.asyncio
async def test_streaming_structured_output_sends_only_the_json(env, monkeypatch):
    run = [
        _init(),
        _text_delta("The capital is Paris."),
        _assistant("The capital is Paris."),
        _result('{"city":"Paris"}', structured_output={"city": "Paris"}, stop_reason="tool_use"),
    ]
    _install(monkeypatch, run)
    response = await _chat(stream=True, response_format={"type": "json_object"})
    events = await _sse(response)

    contents = [e["choices"][0]["delta"].get("content") for e in events if isinstance(e, dict) and e["choices"]]
    assert [c for c in contents if c] == ['{"city": "Paris"}']


# --- Concurrency -----------------------------------------------------------------------


@pytest.mark.asyncio
async def test_concurrency_limit(env, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_MAX_CONCURRENCY", "1")
    release = asyncio.Event()
    started: list[int] = []

    async def first_blocks():
        started.append(1)
        await release.wait()

    async def second_runs():
        started.append(2)

    _install(monkeypatch, [_init(), first_blocks, *_success_run()[1:]], [_init(), second_runs, *_success_run()[1:]])
    first = asyncio.create_task(_chat())
    second = asyncio.create_task(_chat())
    for _ in range(20):
        await asyncio.sleep(0)
    assert started == [1]
    assert cc._concurrency.in_flight == 1 and cc._concurrency.waiting == 1

    release.set()
    responses = await asyncio.gather(first, second)
    assert [r.status_code for r in responses] == [200, 200]
    assert started == [1, 2]
    assert cc._concurrency.in_flight == 0


# --- Status, validation, models -----------------------------------------------------------


@pytest.mark.asyncio
async def test_status_and_validation(env, monkeypatch):
    _install(monkeypatch, _success_run())
    await _chat()

    request = _request("/status")
    request.app.state.provider_status = {}
    status = await app_module.provider_status(request)
    assert status["providers"]["anthropic"]["ok"] is True
    assert status["claude_code"]["token"] == {"saved": True, "source": "env", "masked": "sk-ant-oat01-…6789", "saved_at": None}
    assert status["claude_code"]["last_request"]["http_status"] == 200
    assert "anthropic_rate_limits" not in status

    async with httpx.AsyncClient() as client:
        assert (await validate_provider("anthropic", client)).ok
        monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN")
        result = await validate_provider("anthropic", client)
    assert not result.ok and result.detail.startswith("no Claude Code OAuth token")


@pytest.mark.asyncio
async def test_startup_reloads_the_saved_status(env):
    now = datetime.now(UTC)
    fresh_reset = (now + timedelta(hours=3)).isoformat()
    old_reset = (now - timedelta(days=9)).isoformat()
    env.store[cc.STATUS_KEY] = json.dumps({"last_success_at": "2026-12-01T00:00:00+00:00", "claude_code_version": "2.1.300"})
    env.store[cc.STATUSLINE_KEY] = json.dumps(
        {
            "seen_at": now.isoformat(),
            "host": "luke",
            "windows": {
                "five_hour": {"utilization": 0.25, "resets_at": fresh_reset, "seen_at": now.isoformat()},
                "expired_window": {"utilization": 0.9, "resets_at": old_reset, "seen_at": old_reset},
            },
        }
    )
    await cc.startup()
    assert cc._status["last_success_at"] == "2026-12-01T00:00:00+00:00"
    assert cc._statusline["host"] == "luke"
    assert list(cc._statusline["windows"].keys()) == ["five_hour"]
    assert cc._statusline["windows"]["five_hour"]["utilization"] == 0.25
    assert cc.cli_version() == "2.1.300"
    assert (env.tmp_path / "claude" / "cwd").is_dir()

    # If every saved statusline window is expired, startup clears _statusline rather than leaving an empty shell.
    cc._statusline.clear()
    env.store[cc.STATUSLINE_KEY] = json.dumps(
        {
            "seen_at": old_reset,
            "host": "luke",
            "windows": {"stale_only": {"utilization": 0.5, "resets_at": old_reset, "seen_at": old_reset}},
        }
    )
    await cc.startup()
    assert cc._statusline == {}


# --- Statusline ingest --------------------------------------------------------------------


def test_statusline_script_parses_as_python_39():
    source = (Path(__file__).resolve().parents[1] / "scripts" / "claude_statusline.py").read_text(encoding="utf-8")
    ast.parse(source, feature_version=(3, 9))


@pytest.mark.asyncio
async def test_statusline_ingest_and_merge(env):
    now = int(time.time())
    five_reset_1 = now + 3600
    five_reset_2 = now + 7200
    seven_reset = now + 86400
    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        first = await client.post(
            "/claude-code/statusline",
            json={
                "host": "luke",
                "version": "2.1.346",
                "model": {"id": "claude-opus-5-6", "display_name": "Claude Opus 5.6"},
                "cwd": "/should/not/be/stored",
                "rate_limits": {
                    "five_hour": {"used_percentage": 34.5, "resets_at": five_reset_1},
                    "seven_day": {"used_percentage": 12, "resets_at": seven_reset},
                },
            },
        )
        assert first.status_code == 200
        body = first.json()
        assert body["recorded"] is True
        assert body["statusline"]["host"] == "luke"
        assert body["statusline"]["claude_code_version"] == "2.1.346"
        assert body["statusline"]["model"] == "claude-opus-5-6"
        assert "cwd" not in body["statusline"]
        assert body["statusline"]["windows"]["five_hour"]["utilization"] == 0.345
        assert body["statusline"]["windows"]["seven_day"]["utilization"] == 0.12
        assert body["statusline"]["windows"]["five_hour"]["resets_at"].endswith("+00:00")

        # Partial update with a newer reset replaces five_hour (even at lower utilization),
        # keeps seven_day intact, and carries forward prior claude_code_version.
        second = await client.post(
            "/claude-code/statusline",
            json={
                "host": "bobafett",
                "rate_limits": {
                    "five_hour": {"used_percentage": 0, "resets_at": five_reset_2},
                },
            },
        )
        assert second.status_code == 200
        second_body = second.json()["statusline"]
        windows = second_body["windows"]
        assert windows["five_hour"]["utilization"] == 0.0
        assert windows["five_hour"]["host"] == "bobafett"
        assert windows["seven_day"]["utilization"] == 0.12
        assert windows["seven_day"]["host"] == "luke"
        assert second_body["claude_code_version"] == "2.1.346"

        # A post omitting host and version still retains top-level metadata from earlier posts.
        third = await client.post(
            "/claude-code/statusline",
            json={"rate_limits": {"five_hour": {"used_percentage": 10, "resets_at": five_reset_2}}},
        )
        assert third.status_code == 200
        third_body = third.json()["statusline"]
        assert third_body["host"] == "bobafett"
        assert third_body["claude_code_version"] == "2.1.346"

        # Null/empty rate_limits (fresh session before first turn) must not clobber saved data.
        empty = await client.post("/claude-code/statusline", json={"rate_limits": None})
        assert empty.status_code == 200
        assert empty.json() == {"recorded": False, "reason": "no_rate_limits"}
        assert json.loads(env.store[cc.STATUSLINE_KEY])["windows"]["seven_day"]["utilization"] == 0.12

        # Exposed in /status.
        app_module.app.state.provider_status = {}
        status_resp = await client.get("/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["claude_code"]["statusline"]["windows"]["five_hour"]["utilization"] == 0.1


@pytest.mark.asyncio
async def test_statusline_rejects_stale_and_prunes_expired(env):  # noqa: ARG001
    now = datetime.now(UTC)
    reset_t1 = int((now + timedelta(hours=3)).timestamp())
    reset_t0 = int((now + timedelta(hours=1)).timestamp())
    reset_t2 = int((now + timedelta(hours=8)).timestamp())

    # Seed two expired windows (9 days past resets_at, and null resets_at 9 days past seen_at).
    old_iso = (now - timedelta(days=9)).isoformat()
    cc._statusline.update(
        {
            "seen_at": old_iso,
            "host": "luke",
            "windows": {
                "expired_reset": {"utilization": 0.4, "resets_at": old_iso, "seen_at": old_iso},
                "expired_null_reset": {"utilization": 0.3, "resets_at": None, "seen_at": old_iso},
            },
        }
    )

    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Fresh post records 60% and prunes both 9-day-old windows.
        r1 = await client.post(
            "/claude-code/statusline",
            json={"rate_limits": {"five_hour": {"used_percentage": 60, "resets_at": reset_t1}}},
        )
        assert r1.status_code == 200
        assert r1.json()["recorded"] is True
        assert list(r1.json()["statusline"]["windows"].keys()) == ["five_hour"]

        # Lower utilization for the same resets_at is stale and ignored.
        r2 = await client.post(
            "/claude-code/statusline",
            json={"rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": reset_t1}}},
        )
        assert r2.status_code == 200
        assert r2.json() == {"recorded": False, "reason": "stale"}
        assert cc._statusline["windows"]["five_hour"]["utilization"] == 0.6

        # Earlier resets_at is stale and ignored even at higher utilization.
        r3 = await client.post(
            "/claude-code/statusline",
            json={"rate_limits": {"five_hour": {"used_percentage": 95, "resets_at": reset_t0}}},
        )
        assert r3.status_code == 200
        assert r3.json() == {"recorded": False, "reason": "stale"}
        assert cc._statusline["windows"]["five_hour"]["utilization"] == 0.6

        # Later resets_at (rolled over) with lower utilization is accepted.
        r4 = await client.post(
            "/claude-code/statusline",
            json={"rate_limits": {"five_hour": {"used_percentage": 5, "resets_at": reset_t2}}},
        )
        assert r4.status_code == 200
        assert r4.json()["recorded"] is True
        assert cc._statusline["windows"]["five_hour"]["utilization"] == 0.05


@pytest.mark.asyncio
async def test_statusline_saves_the_finished_weeks_final_reading(env, monkeypatch):
    now = datetime.now(UTC)
    week1 = int((now + timedelta(hours=1)).timestamp())
    week2 = week1 + 7 * 86400
    week3 = week2 + 7 * 86400
    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:

        async def post(pct, resets_at):
            return await client.post(
                "/claude-code/statusline",
                json={"rate_limits": {"seven_day": {"used_percentage": pct, "resets_at": resets_at}}},
            )

        await post(40, week1)
        await post(63, week1)
        await post(64, week1 + 5)  # the same window, its reset time a few seconds off
        assert cc.PREVIOUS_WEEK_KEY not in env.store

        # If saving the finished week fails, nothing moves on, so the next post can try again.
        save = cc.set_setting

        async def failing(key, value):
            if key == cc.PREVIOUS_WEEK_KEY:
                raise RuntimeError("database down")
            await save(key, value)

        monkeypatch.setattr(cc, "set_setting", failing)
        assert (await post(0, week2)).status_code == 503
        assert cc._statusline["windows"]["seven_day"]["utilization"] == 0.64
        monkeypatch.setattr(cc, "set_setting", save)

        assert (await post(0, week2)).json()["recorded"] is True
        saved = json.loads(env.store[cc.PREVIOUS_WEEK_KEY])
        assert saved["utilization"] == 0.64
        assert datetime.fromisoformat(saved["resets_at"]).timestamp() == week1 + 5
        assert saved["seen_at"]

        # A week that ended below 2% says too little: the earlier one is kept.
        await post(1, week2)
        await post(0, week3)
        assert json.loads(env.store[cc.PREVIOUS_WEEK_KEY]) == saved


@pytest.mark.asyncio
async def test_statusline_sanitizes_bug_52326_and_rejects_bad_input(env):  # noqa: ARG001
    now = datetime.now(UTC)
    future_epoch = int((now + timedelta(hours=3)).timestamp())
    future_iso = (now + timedelta(days=1)).replace(microsecond=0).isoformat().replace("+00:00", "Z")
    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Bug #52326: resets_at epoch leaked into used_percentage; valid window still accepted,
        # rounding artifact 100.4 clamps to 1.0, leaked epoch and huge ints are dropped (not 503).
        huge = 10**400
        resp = await client.post(
            "/claude-code/statusline",
            json={
                "rate_limits": {
                    "five_hour": {"used_percentage": future_epoch, "resets_at": future_epoch},
                    "seven_day": {"used_percentage": 100.4, "resets_at": future_iso},
                    "bad_bool": {"used_percentage": True, "resets_at": future_epoch},
                    "bad_neg": {"used_percentage": -5, "resets_at": future_epoch},
                    "../bad": {"used_percentage": 10, "resets_at": future_epoch},
                }
            },
        )
        assert resp.status_code == 200
        windows = resp.json()["statusline"]["windows"]
        assert list(windows.keys()) == ["seven_day"]
        assert windows["seven_day"]["utilization"] == 1.0
        assert windows["seven_day"]["resets_at"].endswith("+00:00")

        # 400-digit ints in used_percentage / resets_at must not trigger OverflowError -> 503.
        huge_body = f'{{"rate_limits":{{"five_hour":{{"used_percentage":{huge},"resets_at":{huge}}}}}}}'.encode()
        huge_resp = await client.post("/claude-code/statusline", content=huge_body)
        assert huge_resp.status_code == 200
        assert huge_resp.json() == {"recorded": False, "reason": "no_rate_limits"}

        # Malformed JSON: invalid text, non-object, 5000-digit int (ValueError), deeply nested array (RecursionError).
        assert (await client.post("/claude-code/statusline", content=b"not json")).status_code == 400
        assert (await client.post("/claude-code/statusline", json=[1, 2, 3])).status_code == 400
        assert (await client.post("/claude-code/statusline", content=b'{"x":' + b"9" * 5000 + b"}")).status_code == 400
        assert (await client.post("/claude-code/statusline", content=b"[" * 2000 + b"]" * 2000)).status_code == 400

        # Oversized payloads: regular body, large Content-Length with tiny body, and chunked stream with no Content-Length.
        assert (await client.post("/claude-code/statusline", content=b"x" * (65 * 1024))).status_code == 413
        assert (await client.post("/claude-code/statusline", content=b"{}", headers={"content-length": "999999"})).status_code == 413

        async def huge_chunks():
            for _ in range(100):
                yield b"a" * 1024

        assert (await client.post("/claude-code/statusline", content=huge_chunks())).status_code == 413


def test_statusline_script_helpers_and_sync_wrap(tmp_path, monkeypatch):
    import importlib.util
    import subprocess
    import sys
    import threading
    from http.server import BaseHTTPRequestHandler, HTTPServer

    script_path = Path(__file__).resolve().parents[1] / "scripts" / "claude_statusline.py"
    spec = importlib.util.spec_from_file_location("claude_statusline", script_path)
    mod = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(mod)

    monkeypatch.delenv("LLM_PROXY_BASE_URL", raising=False)
    monkeypatch.setenv("LLM_PROXY_URL", "http://proxy.test:6969/v1")
    assert mod.resolve_endpoint() == "http://proxy.test:6969/claude-code/statusline"
    assert mod.resolve_endpoint("") is None
    assert mod.resolve_endpoint("http://other:6969/") == "http://other:6969/claude-code/statusline"
    assert mod.resolve_endpoint("http://other:6969/claude-code/statusline") == "http://other:6969/claude-code/statusline"

    extracted = mod.extract_rate_limits(
        {
            "rate_limits": {
                "five_hour": {"used_percentage": 0, "resets_at": 1798140000},
                "seven_day": {"used_percentage": 1798300000, "resets_at": 1798300000},
                "overflow": {"used_percentage": 10**400, "resets_at": 10**400},
            }
        }
    )
    assert extracted == {"five_hour": {"used_percentage": 0.0, "resets_at": 1798140000}}

    outgoing = mod.build_outgoing_payload(
        {
            "cwd": "/private/secret",
            "version": "2.1.346",
            "model": {"id": "claude-opus-5-6", "display_name": "Opus", "extra": "drop"},
        },
        extracted,
        "luke",
    )
    assert outgoing == {
        "rate_limits": extracted,
        "host": "luke",
        "version": "2.1.346",
        "model": {"id": "claude-opus-5-6", "display_name": "Opus"},
    }

    # Dedup, throttle while active, retry cooldown, and session pruning.
    session_state = {"last_sent_at": 1000.0, "last_rate_limits": extracted, "last_attempt_at": 1000.0, "last_transcript_fp": "fp1"}
    # Fingerprint changing every refresh with fixed limits still respects min_interval (60 s) and retry_cooldown (15 s).
    assert not mod.should_send(session_state, extracted, now=1005.0, min_interval=60.0, retry_cooldown=15.0, transcript_fp="fp2")
    assert not mod.should_send(session_state, extracted, now=1030.0, min_interval=60.0, retry_cooldown=15.0, transcript_fp="fp3")
    assert mod.should_send(session_state, extracted, now=1061.0, min_interval=60.0, retry_cooldown=15.0, transcript_fp="fp4")
    # Changed limits respect retry_cooldown, then send immediately without waiting for min_interval.
    changed = {"five_hour": {"used_percentage": 1.0, "resets_at": 1798140000}}
    assert not mod.should_send(session_state, changed, now=1005.0, min_interval=60.0, retry_cooldown=15.0, transcript_fp="fp1")
    assert mod.should_send(session_state, changed, now=1016.0, min_interval=60.0, retry_cooldown=15.0, transcript_fp="fp1")
    # No rate limits and unchanged transcript does not send even after min_interval.
    no_limits_state = {"last_sent_at": 1000.0, "last_rate_limits": {}, "last_attempt_at": 1000.0, "last_transcript_fp": "fp1"}
    assert not mod.should_send(no_limits_state, {}, now=1100.0, min_interval=60.0, retry_cooldown=15.0, transcript_fp="fp1")
    assert mod.should_send(no_limits_state, {}, now=1100.0, min_interval=60.0, retry_cooldown=15.0, transcript_fp="fp2")

    pruned = mod.prune_sessions(
        {"fresh": {"last_attempt_at": 100000.0}, "old": {"last_attempt_at": 1000.0}},
        now=100000.0,
    )
    assert list(pruned.keys()) == ["fresh"]

    # End-to-end POST + wrapped command pass-through + two alternating sessions sharing one state file.
    received: list[dict] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length", "0"))
            received.append({"path": self.path, "body": json.loads(self.rfile.read(length))})
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b'{"recorded":true}')

        def log_message(self, format, *args):  # noqa: A002, ARG002
            pass

    server = HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        state_file = tmp_path / "state.json"
        base_url = f"http://127.0.0.1:{server.server_port}/v1"
        cmd = [
            sys.executable,
            str(script_path),
            "--sync",
            "--url",
            base_url,
            "--host",
            "test-host",
            "--state-file",
            str(state_file),
            "--",
            sys.executable,
            "-c",
            "import json, sys; d = json.load(sys.stdin); print('wrapped:' + d['model']['display_name'])",
        ]
        sess_a = json.dumps(
            {
                "session_id": "sess-a",
                "version": "2.1.346",
                "model": {"display_name": "Claude Opus"},
                "rate_limits": {"five_hour": {"used_percentage": 60.0, "resets_at": 1798140000}},
            }
        ).encode()
        sess_b = json.dumps(
            {
                "session_id": "sess-b",
                "version": "2.1.346",
                "model": {"display_name": "Claude Sonnet"},
                "rate_limits": {"five_hour": {"used_percentage": 20.0, "resets_at": 1798140000}},
            }
        ).encode()

        # Alternating A, B, A, B within one interval sends once per session (2 total, not 4).
        r_a1 = subprocess.run(cmd, input=sess_a, capture_output=True, check=True)
        r_b1 = subprocess.run(cmd, input=sess_b, capture_output=True, check=True)
        r_a2 = subprocess.run(cmd, input=sess_a, capture_output=True, check=True)
        r_b2 = subprocess.run(cmd, input=sess_b, capture_output=True, check=True)

        assert r_a1.stdout.decode().strip() == "wrapped:Claude Opus"
        assert r_b1.stdout.decode().strip() == "wrapped:Claude Sonnet"
        assert r_a2.stdout.decode().strip() == "wrapped:Claude Opus"
        assert r_b2.stdout.decode().strip() == "wrapped:Claude Sonnet"
        assert len(received) == 2
        assert received[0]["path"] == "/claude-code/statusline"
        assert received[0]["body"]["host"] == "test-host"
        assert received[0]["body"]["rate_limits"]["five_hour"]["used_percentage"] == 60.0
        assert received[1]["body"]["rate_limits"]["five_hour"]["used_percentage"] == 20.0

        # Transcript parsing: deduplicates streaming message.id, excludes cache_read, includes subagents,
        # and --backfill groups main + subagent files under the parent session_id.
        projects = tmp_path / "projects" / "proj-a"
        sub_dir = projects / "sess-x" / "subagents"
        sub_dir.mkdir(parents=True)
        now_dt = datetime.now(UTC).replace(minute=15, second=0, microsecond=0)
        ts1 = now_dt.isoformat().replace("+00:00", "Z")
        ts2 = (now_dt + timedelta(minutes=10)).isoformat().replace("+00:00", "Z")
        main_jsonl = projects / "sess-x.jsonl"
        main_jsonl.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "timestamp": ts1,
                            "message": {
                                "id": "msg_1",
                                "usage": {
                                    "input_tokens": 10,
                                    "cache_creation_input_tokens": 500,
                                    "cache_read_input_tokens": 99999,
                                    "output_tokens": 20,
                                },
                            },
                        }
                    ),
                    # Streaming update for the same msg_1 with final higher output_tokens.
                    json.dumps(
                        {
                            "timestamp": ts1,
                            "message": {
                                "id": "msg_1",
                                "usage": {
                                    "input_tokens": 10,
                                    "cache_creation_input_tokens": 500,
                                    "cache_read_input_tokens": 99999,
                                    "output_tokens": 200,
                                },
                            },
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        (sub_dir / "agent-1.jsonl").write_text(
            json.dumps(
                {
                    "timestamp": ts2,
                    "message": {
                        "id": "msg_sub",
                        "usage": {"input_tokens": 5, "cache_creation_input_tokens": 100, "cache_read_input_tokens": 50000, "output_tokens": 50},
                    },
                }
            )
            + "\n",
            encoding="utf-8",
        )
        buckets = mod.extract_transcript_token_buckets(mod.collect_session_transcript_files(main_jsonl), now=now_dt + timedelta(minutes=20))
        assert len(buckets) == 1
        assert buckets[0]["tok_in"] == 615  # (10 + 500) + (5 + 100); cache_read excluded
        assert buckets[0]["tok_out"] == 250  # 200 (deduped) + 50

        received.clear()
        sessions_sent, buckets_sent, tokens_total = mod.run_backfill(
            f"http://127.0.0.1:{server.server_port}/claude-code/statusline",
            host="test-host",
            projects_dir=tmp_path / "projects",
            days=8,
        )
        assert (sessions_sent, buckets_sent, tokens_total) == (1, 1, 865)
        assert len(received) == 1
        assert received[0]["body"]["session_id"] == "sess-x"
        assert received[0]["body"]["token_buckets"][0]["tok_in"] == 615

        # Finding 3: a message straddling an hour boundary stays in its earliest hour with the larger counts.
        straddle_file = tmp_path / "straddle.jsonl"
        straddle_t1 = datetime(2026, 12, 24, 10, 59, 58, tzinfo=UTC)
        straddle_t2 = datetime(2026, 12, 24, 11, 0, 3, tzinfo=UTC)
        straddle_file.write_text(
            "\n".join(
                [
                    json.dumps(
                        {
                            "timestamp": straddle_t1.isoformat().replace("+00:00", "Z"),
                            "message": {"id": "msg_straddle", "usage": {"input_tokens": 100, "output_tokens": 10}},
                        }
                    ),
                    json.dumps(
                        {
                            "timestamp": straddle_t2.isoformat().replace("+00:00", "Z"),
                            "message": {"id": "msg_straddle", "usage": {"input_tokens": 100, "output_tokens": 250}},
                        }
                    ),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        straddle_buckets = mod.extract_transcript_token_buckets([straddle_file], now=straddle_t2 + timedelta(minutes=5))
        assert straddle_buckets == [{"bucket_start": "2026-12-24T10:00:00+00:00", "tok_in": 100, "tok_out": 250}]

        # Finding 2: >150 hourly buckets -> run_backfill chunks 150 + 50; live send_and_record sends newest 150.
        long_projects = tmp_path / "long_projects" / "proj-long"
        long_projects.mkdir(parents=True)
        long_file = long_projects / "sess-long.jsonl"
        base_hour = datetime.now(UTC).replace(minute=5, second=0, microsecond=0) - timedelta(hours=199)
        long_lines = [
            json.dumps(
                {
                    "timestamp": (base_hour + timedelta(hours=i)).isoformat().replace("+00:00", "Z"),
                    "message": {"id": f"m_{i}", "usage": {"input_tokens": 10, "output_tokens": 5}},
                }
            )
            for i in range(200)
        ]
        long_file.write_text("\n".join(long_lines) + "\n", encoding="utf-8")

        received.clear()
        s_cnt, b_cnt, t_cnt = mod.run_backfill(
            f"http://127.0.0.1:{server.server_port}/claude-code/statusline",
            host="test-host",
            projects_dir=tmp_path / "long_projects",
            days=10,
        )
        assert (s_cnt, b_cnt, t_cnt) == (1, 200, 3000)
        assert [len(r["body"]["token_buckets"]) for r in received] == [150, 50]

        received.clear()
        ok_live = mod.send_and_record(
            f"http://127.0.0.1:{server.server_port}/claude-code/statusline",
            {"host": "test-host"},
            tmp_path / "live-state.json",
            session_id="sess-long",
            transcript_path=long_file,
            transcript_fp="fp-long",
            timeout_s=5.0,
        )
        assert ok_live is True
        assert len(received) == 1
        assert len(received[0]["body"]["token_buckets"]) == 150
        # Newest 150 hours kept (ends with the latest hour).
        expected_last_hour = (base_hour + timedelta(hours=199)).replace(minute=0).isoformat()
        assert received[0]["body"]["token_buckets"][-1]["bucket_start"] == expected_last_hour

        # Finding 4: shared message.id across an older original session and a newer forked session is counted once.
        import os

        fork_projects = tmp_path / "fork_projects" / "proj-f"
        fork_projects.mkdir(parents=True)
        fork_ts = datetime.now(UTC).replace(minute=10, second=0, microsecond=0).isoformat().replace("+00:00", "Z")
        orig_file = fork_projects / "sess-orig.jsonl"
        fork_file = fork_projects / "sess-fork.jsonl"
        orig_file.write_text(
            json.dumps({"timestamp": fork_ts, "message": {"id": "shared_msg", "usage": {"input_tokens": 100, "output_tokens": 50}}}) + "\n",
            encoding="utf-8",
        )
        fork_file.write_text(
            "\n".join(
                [
                    json.dumps({"timestamp": fork_ts, "message": {"id": "shared_msg", "usage": {"input_tokens": 100, "output_tokens": 50}}}),
                    json.dumps({"timestamp": fork_ts, "message": {"id": "fork_only", "usage": {"input_tokens": 20, "output_tokens": 10}}}),
                ]
            )
            + "\n",
            encoding="utf-8",
        )
        now_ts = time.time()
        os.utime(orig_file, (now_ts - 60, now_ts - 60))
        os.utime(fork_file, (now_ts, now_ts))

        received.clear()
        s_cnt, b_cnt, t_cnt = mod.run_backfill(
            f"http://127.0.0.1:{server.server_port}/claude-code/statusline",
            host="test-host",
            projects_dir=tmp_path / "fork_projects",
            days=8,
        )
        assert (s_cnt, b_cnt, t_cnt) == (2, 2, 180)
        by_session = {r["body"]["session_id"]: r["body"]["token_buckets"][0] for r in received}
        assert by_session["sess-orig"]["tok_in"] == 100 and by_session["sess-orig"]["tok_out"] == 50
        assert by_session["sess-fork"]["tok_in"] == 20 and by_session["sess-fork"]["tok_out"] == 10
    finally:
        server.shutdown()
        server.server_close()


@pytest.mark.asyncio
async def test_statusline_token_buckets_idempotent_upsert(settings_db, monkeypatch):
    from sqlalchemy import select

    monkeypatch.setattr(db_module, "SessionLocal", settings_db)
    monkeypatch.setattr(cc, "_statusline", {})
    hour_iso = datetime.now(UTC).replace(minute=30, second=0, microsecond=0).isoformat()
    expected_hour = datetime.now(UTC).replace(minute=0, second=0, microsecond=0)

    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Pure token-bucket post (no rate_limits) is accepted and stored truncated to the hour.
        r1 = await client.post(
            "/claude-code/statusline",
            json={
                "host": "luke",
                "session_id": "sess-1",
                "token_buckets": [
                    {"bucket_start": hour_iso, "tok_in": 1000, "tok_out": 250},
                    {"bucket_start": hour_iso, "tok_in": 1500, "tok_out": 200},  # duplicate hour in same batch
                    {"bucket_start": "2020-01-01T00:00:00Z", "tok_in": 999, "tok_out": 999},  # >30d old dropped
                    {"bucket_start": hour_iso, "tok_in": -5, "tok_out": 10},  # negative dropped
                ],
            },
        )
        assert r1.status_code == 200
        assert r1.json() == {"recorded": True, "buckets_recorded": 1}

        # Out-of-order smaller reading does not regress stored max; larger reading advances it.
        r2 = await client.post(
            "/claude-code/statusline",
            json={
                "host": "luke",
                "session_id": "sess-1",
                "token_buckets": [{"bucket_start": hour_iso, "tok_in": 500, "tok_out": 400}],
            },
        )
        assert r2.status_code == 200

    async with settings_db() as session:
        rows = (await session.execute(select(db_module.ClaudeCodeTokenUsage))).scalars().all()
        assert len(rows) == 1
        assert rows[0].host == "luke" and rows[0].session_id == "sess-1"
        assert rows[0].bucket_start.replace(tzinfo=UTC) == expected_hour
        assert rows[0].tok_in == 1500
        assert rows[0].tok_out == 400


@pytest.mark.asyncio
async def test_statusline_partial_failure_handling(env, monkeypatch):  # noqa: ARG001
    future_reset = int((datetime.now(UTC) + timedelta(hours=3)).timestamp())
    hour_iso = datetime.now(UTC).replace(minute=0, second=0, microsecond=0).isoformat()
    upsert_calls: list[tuple] = []

    async def failing_upsert(host, session_id, buckets):
        upsert_calls.append((host, session_id, buckets))
        raise RuntimeError("bucket db down")

    monkeypatch.setattr(cc, "upsert_token_buckets", failing_upsert)
    transport = httpx.ASGITransport(app=app_module.app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        # Fresh rate limits saved, bucket upsert fails -> 200 with recorded=True and buckets_error=True.
        r1 = await client.post(
            "/claude-code/statusline",
            json={
                "host": "luke",
                "session_id": "s1",
                "rate_limits": {"five_hour": {"used_percentage": 40, "resets_at": future_reset}},
                "token_buckets": [{"bucket_start": hour_iso, "tok_in": 100, "tok_out": 50}],
            },
        )
        assert r1.status_code == 200
        body1 = r1.json()
        assert body1["recorded"] is True
        assert body1["buckets_error"] is True
        assert body1["statusline"]["windows"]["five_hour"]["utilization"] == 0.4

        # Stale limits + failing bucket upsert -> 503 (nothing was saved).
        r2 = await client.post(
            "/claude-code/statusline",
            json={
                "host": "luke",
                "session_id": "s1",
                "rate_limits": {"five_hour": {"used_percentage": 20, "resets_at": future_reset}},
                "token_buckets": [{"bucket_start": hour_iso, "tok_in": 100, "tok_out": 50}],
            },
        )
        assert r2.status_code == 503

        # Absent limits + failing bucket upsert -> 503.
        r3 = await client.post(
            "/claude-code/statusline",
            json={
                "host": "luke",
                "session_id": "s1",
                "token_buckets": [{"bucket_start": hour_iso, "tok_in": 100, "tok_out": 50}],
            },
        )
        assert r3.status_code == 503

        # record_statusline failing -> 503 and upsert_token_buckets is not called.
        upsert_calls.clear()

        async def failing_record(payload):  # noqa: ARG001
            raise RuntimeError("settings db down")

        monkeypatch.setattr(cc, "record_statusline", failing_record)
        r4 = await client.post(
            "/claude-code/statusline",
            json={
                "host": "luke",
                "session_id": "s1",
                "rate_limits": {"five_hour": {"used_percentage": 50, "resets_at": future_reset}},
                "token_buckets": [{"bucket_start": hour_iso, "tok_in": 100, "tok_out": 50}],
            },
        )
        assert r4.status_code == 503
        assert upsert_calls == []


def test_anthropic_models_from_models_dev():
    models_dev = {
        "anthropic": {
            "models": {
                "claude-sonnet-5": {"name": "Claude Sonnet 5", "release_date": "2026-06-29", "limit": {"context": 1_000_000, "output": 128_000}},
                "claude-opus-4-5": {"name": "Claude Opus 4.5", "status": "deprecated"},
            }
        }
    }
    models = models_module.anthropic_models(models_dev, {"opus": "claude-opus-4-5"})
    ids = [m["id"] for m in models]
    assert ids[:2] == ["claude-opus-4-5", "claude-sonnet-5"]
    assert ids[2:] == list(models_module.CLAUDE_CODE_ALIASES)
    assert models[0]["status"] == "deprecated"
    assert {m["id"]: m["resolves_to"] for m in models if "resolves_to" in m} == {"opus": "claude-opus-4-5", "opus[1m]": "claude-opus-4-5"}
    assert models_module.anthropic_models({}, {})[0]["id"] == "default"


@pytest.mark.asyncio
async def test_resolve_aliases(cli_models, monkeypatch):
    cli_models[:] = [{"value": "haiku", "resolvedModel": "claude-haiku-5-5"}, {"value": "custom"}]
    assert await cc.resolve_aliases() == {"haiku": "claude-haiku-5-5"}

    async def no_cli():
        raise TimeoutError

    monkeypatch.setattr(cc, "list_cli_models", no_cli)
    assert await cc.resolve_aliases() == {}


@pytest.mark.asyncio
async def test_anthropic_models_need_no_api_key(monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY", raising=False)
    models_module.get_provider_config.cache_clear()

    async def fake_models_dev(client):  # noqa: ARG001
        return {"anthropic": {"models": {"claude-fable-5-1": {"name": "Claude Fable 5.1", "limit": {"context": 1_000_000, "output": 128_000}}}}}

    monkeypatch.setattr(models_module, "_fetch_models_dev", fake_models_dev)
    try:
        results = await models_module.fetch_all_models(providers=("anthropic",))
    finally:
        models_module.get_provider_config.cache_clear()
    fable = results["anthropic"][0]
    assert fable["id"] == "claude-fable-5-1"
    assert fable["context_length"] == 1_000_000 and fable["max_output_tokens"] == 128_000
    assert "opus[1m]" in [m["id"] for m in results["anthropic"]]


# --- Settings (real SQLite) ---------------------------------------------------------------


@pytest_asyncio.fixture
async def settings_db(monkeypatch):
    engine = create_async_engine("sqlite+aiosqlite://", echo=False)
    session_factory = async_sessionmaker(engine, expire_on_commit=False)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    monkeypatch.setattr(settings_module, "SessionLocal", session_factory)
    settings_module.clear_cache()
    yield session_factory
    settings_module.clear_cache()
    await engine.dispose()


@pytest.mark.asyncio
async def test_settings_round_trip(settings_db):  # noqa: ARG001
    assert await settings_module.get_setting("k") is None
    await settings_module.set_setting("k", "one")
    await settings_module.set_setting("k", "two")  # upsert
    saved = await settings_module.get_setting("k")
    assert saved.value == "two" and saved.updated_at.tzinfo is not None
    await settings_module.delete_setting("k")
    assert await settings_module.get_setting("k") is None


@pytest.mark.asyncio
async def test_get_cached_reuses_and_survives_failures(settings_db, monkeypatch):  # noqa: ARG001
    await settings_module.set_setting("k", "v1")
    assert (await settings_module.get_cached("k", ttl_s=60)).value == "v1"
    async with settings_db() as session:  # changed behind the cache's back
        row = await session.get(settings_module.Setting, "k")
        row.value = "v2"
        await session.commit()
    assert (await settings_module.get_cached("k", ttl_s=60)).value == "v1"
    assert (await settings_module.get_cached("k", ttl_s=0)).value == "v2"

    async def broken(key):  # noqa: ARG001
        raise RuntimeError("db down")

    monkeypatch.setattr(settings_module, "get_setting", broken)
    assert (await settings_module.get_cached("k", ttl_s=0)).value == "v2"


@pytest.mark.asyncio
async def test_token_from_the_settings_table(settings_db, monkeypatch, tmp_path):  # noqa: ARG001
    monkeypatch.delenv("CLAUDE_CODE_OAUTH_TOKEN", raising=False)
    assert (await cc.get_token()).source == "none"
    await settings_module.set_setting(cc.TOKEN_KEY, f"  {TOKEN}\n")
    token = await cc.get_token()
    assert token.value == TOKEN and token.source == "db" and token.saved_at is not None
    assert await cc.config_error() is None
