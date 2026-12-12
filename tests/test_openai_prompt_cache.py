import json
import logging
from types import SimpleNamespace

import httpx
import pytest
from starlette.requests import Request

from llmproxy import app as app_module
from llmproxy.app import _inject_openai_prompt_cache_mode, _supports_prompt_cache_options
from llmproxy.providers import ProviderConfig
from llmproxy.schemas import ChatCompletionRequest

PAYLOAD = {"model": "gpt-6.2-sol", "messages": [{"role": "user", "content": "hi"}], "stream": False}


@pytest.mark.parametrize(
    ("model", "expected"),
    [
        ("gpt-5.6-sol", True),
        ("gpt-5.6", True),
        ("gpt-6.1-terra", True),
        ("gpt-6.2-astra", True),
        ("gpt-6", True),
        ("gpt-10.0-x", True),
        # Answered with 400 "prompt_cache_options is not supported on this model".
        ("gpt-5.5", False),
        ("gpt-5.4-mini", False),
        ("gpt-5-nano", False),
        ("gpt-4o-mini", False),
        ("gpt-4.1", False),
        ("o3", False),
        ("text-embedding-3-small", False),
    ],
)
def test_supports_prompt_cache_options(model, expected):
    assert _supports_prompt_cache_options(model) is expected


def test_unset_leaves_requests_alone(monkeypatch):
    monkeypatch.delenv("OPENAI_PROMPT_CACHE_MODE", raising=False)
    assert _inject_openai_prompt_cache_mode(PAYLOAD, "gpt-6.2-sol") is PAYLOAD


def test_explicit_mode_added_without_mutating_the_trace_payload(monkeypatch):
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_MODE", " Explicit ")
    out = _inject_openai_prompt_cache_mode(PAYLOAD, "gpt-6.2-sol")
    assert out == {**PAYLOAD, "prompt_cache_options": {"mode": "explicit"}}
    assert "prompt_cache_options" not in PAYLOAD


def test_client_choice_and_older_models_untouched(monkeypatch):
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_MODE", "explicit")
    chosen = {**PAYLOAD, "prompt_cache_options": {"mode": "implicit", "ttl": "12h"}}
    assert _inject_openai_prompt_cache_mode(chosen, "gpt-6.2-sol") is chosen
    assert _inject_openai_prompt_cache_mode(PAYLOAD, "gpt-5.5") is PAYLOAD


def test_invalid_mode_ignored_and_logged(monkeypatch, caplog):
    monkeypatch.setenv("OPENAI_PROMPT_CACHE_MODE", "off")
    assert _inject_openai_prompt_cache_mode(PAYLOAD, "gpt-6.2-sol") is PAYLOAD
    with caplog.at_level(logging.WARNING, logger=app_module.LOGGER.name):
        app_module.log_openai_prompt_cache_mode()
    assert "OPENAI_PROMPT_CACHE_MODE='off' ignored" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(("model", "expected"), [("gpt-6.2-sol", {"mode": "explicit"}), ("gpt-5.5", None)])
async def test_chat_request_sent_upstream_carries_the_mode(monkeypatch, model, expected):
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content))
        return httpx.Response(200, json={"id": "x", "object": "chat.completion", "model": model, "choices": [{"message": {"content": "OK"}}]})

    async def fake_record_trace(**kwargs):  # noqa: ARG001
        return None

    monkeypatch.setenv("OPENAI_PROMPT_CACHE_MODE", "explicit")
    monkeypatch.setattr(app_module, "record_trace", fake_record_trace)
    monkeypatch.setattr(
        app_module,
        "get_provider_config",
        lambda name: ProviderConfig(
            name=name, api_key="k", base_url="https://api.openai.com/v1", auth_header="Authorization", auth_prefix="Bearer", auth_query_param=None
        ),
    )

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        scope = {
            "type": "http",
            "http_version": "1.1",
            "method": "POST",
            "path": "/v1/chat/completions",
            "headers": [],
            "query_string": b"",
            "app": SimpleNamespace(state=SimpleNamespace(http_client=client)),
        }
        payload = ChatCompletionRequest(model=f"openai/{model}", messages=[{"role": "user", "content": "hi"}], cache=False)
        response = await app_module.chat_completions(Request(scope, receive=receive), payload)

    assert response.status_code == 200
    (body,) = sent
    assert body.get("prompt_cache_options") == expected
