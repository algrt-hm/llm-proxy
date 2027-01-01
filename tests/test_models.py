import asyncio
import json
from datetime import UTC, datetime, timedelta

import httpx
import pytest

from llmproxy import app as app_module
from llmproxy import models as models_module
from llmproxy.providers import get_provider_config, parse_model


def _setup_app_state(monkeypatch, models: dict, fetched_at: datetime) -> None:
    state = app_module.app.state
    monkeypatch.setattr(state, "provider_models", models, raising=False)
    monkeypatch.setattr(state, "provider_models_fetched_at", fetched_at, raising=False)
    monkeypatch.setattr(state, "provider_models_provider_refreshed_at", {}, raising=False)
    monkeypatch.setattr(state, "provider_models_lock", asyncio.Lock(), raising=False)


@pytest.mark.asyncio
async def test_moonshot_models_listed_from_official_api_and_enriched(monkeypatch):
    """moonshot uses the international API and is ``moonshotai`` on models.dev."""
    for var in ("MOONSHOT_BASE_URL", "MOONSHOT_AUTH_HEADER", "MOONSHOT_AUTH_PREFIX", "MOONSHOT_AUTH_QUERY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("MOONSHOT_API_KEY", "test-moonshot-key")
    get_provider_config.cache_clear()

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.moonshot.ai/v1/models"
        assert request.headers["authorization"] == "Bearer test-moonshot-key"
        return httpx.Response(200, json={"object": "list", "data": [{"id": "kimi-k3.1-pro", "object": "model", "created": 0}]})

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await models_module.fetch_models("moonshot", client)
    finally:
        get_provider_config.cache_clear()

    models_dev = {"moonshotai": {"models": {"kimi-k3.1-pro": {"limit": {"context": 1048576, "output": 1048576}}}}}
    models_module._enrich_models({"moonshot": result}, models_module._build_context_lookup(models_dev))
    assert [m["id"] for m in result] == ["kimi-k3.1-pro"]
    assert result[0]["context_length"] == 1048576


def test_parse_model_moonshot_prefix():
    assert parse_model("moonshot/kimi-k3.1-pro") == ("moonshot", "kimi-k3.1-pro")


@pytest.mark.asyncio
async def test_fetch_models_cerebras_parses_inkling_2_small(monkeypatch):
    for var in ("CEREBRAS_BASE_URL", "CEREBRAS_AUTH_HEADER", "CEREBRAS_AUTH_PREFIX", "CEREBRAS_AUTH_QUERY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("CEREBRAS_API_KEY", "test-cerebras-key")
    get_provider_config.cache_clear()

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://api.cerebras.ai/v1/models"
        assert request.headers["authorization"] == "Bearer test-cerebras-key"
        return httpx.Response(
            200,
            json={
                "object": "list",
                "data": [
                    {"id": "qwen-3.8-27b", "object": "model", "created": 0, "owned_by": "Cerebras"},
                    {"id": "inkling-2-small", "object": "model", "created": 0, "owned_by": "Cerebras"},
                    {"id": "gpt-oss-120b", "object": "model", "created": 0, "owned_by": "Cerebras"},
                ],
            },
        )

    try:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            result = await models_module.fetch_models("cerebras", client)
    finally:
        get_provider_config.cache_clear()

    assert [m["id"] for m in result] == ["gpt-oss-120b", "inkling-2-small", "qwen-3.8-27b"]
    assert all(m["object"] == "model" for m in result)


def test_load_model_cache_exact_boundary_and_all_empty_rejected(tmp_path, monkeypatch):
    fixed_now = datetime(2026, 12, 12, 12, 0, 0, tzinfo=UTC)

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):  # noqa: ARG003
            return fixed_now

    monkeypatch.setattr(models_module, "datetime", FixedDateTime)

    exact_boundary_path = tmp_path / "exact_boundary.json"
    models_module.save_model_cache(
        exact_boundary_path,
        {"cerebras": [{"id": "gpt-oss-120b", "object": "model"}]},
        fetched_at=fixed_now - models_module.CACHE_MAX_AGE,
    )
    assert models_module.load_model_cache(exact_boundary_path) is None

    empty_providers_path = tmp_path / "empty_providers.json"
    models_module.save_model_cache(
        empty_providers_path,
        {"cerebras": [], "openai": []},
        fetched_at=fixed_now - timedelta(minutes=5),
    )
    assert models_module.load_model_cache(empty_providers_path) is None


@pytest.mark.asyncio
async def test_get_or_fetch_models_cache_and_force_refresh(tmp_path, monkeypatch):
    cache_path = tmp_path / "models.json"
    initial = {"cerebras": [{"id": "gpt-oss-120b", "object": "model"}]}
    models_module.save_model_cache(cache_path, initial)

    fetch_calls = 0

    async def fake_fetch_all(providers=None):  # noqa: ARG001
        nonlocal fetch_calls
        fetch_calls += 1
        return {
            "cerebras": [
                {"id": "gpt-oss-120b", "object": "model"},
                {"id": "inkling-2-small", "object": "model"},
            ]
        }

    monkeypatch.setattr(models_module, "fetch_all_models", fake_fetch_all)

    cached_models, cached_ts = await models_module.get_or_fetch_models(cache_path)
    assert fetch_calls == 0
    assert [m["id"] for m in cached_models["cerebras"]] == ["gpt-oss-120b"]
    assert cached_ts.tzinfo is not None

    refreshed_models, refreshed_ts = await models_module.get_or_fetch_models(
        cache_path,
        force_refresh=True,
    )
    assert fetch_calls == 1
    assert [m["id"] for m in refreshed_models["cerebras"]] == ["gpt-oss-120b", "inkling-2-small"]
    assert refreshed_ts >= cached_ts

    disk_data = json.loads(cache_path.read_text())
    assert datetime.fromisoformat(disk_data["fetched_at"]) == refreshed_ts

    reloaded = models_module.load_model_cache(cache_path)
    assert reloaded is not None
    assert [m["id"] for m in reloaded[0]["cerebras"]] == ["gpt-oss-120b", "inkling-2-small"]
    assert reloaded[1] == refreshed_ts


@pytest.mark.asyncio
async def test_get_or_fetch_models_partial_failure_keeps_only_failed_provider(tmp_path, monkeypatch):
    cache_path = tmp_path / "models.json"
    previous = {
        "openai": [{"id": "gpt-5-nano", "object": "model"}],
        "anthropic": [{"id": "claude-sonnet-5", "object": "model"}],
        "perplexity": [{"id": "sonar", "object": "model"}],
    }

    async def fake_fetch_all(providers=None):  # noqa: ARG001
        # openai succeeded with updated list; anthropic failed ([]); perplexity key removed (absent).
        return {
            "openai": [{"id": "gpt-5.4", "object": "model"}],
            "anthropic": [],
        }

    monkeypatch.setattr(models_module, "fetch_all_models", fake_fetch_all)

    merged, _ = await models_module.get_or_fetch_models(
        cache_path,
        force_refresh=True,
        previous=previous,
    )

    assert set(merged.keys()) == {"openai", "anthropic"}
    assert [m["id"] for m in merged["openai"]] == ["gpt-5.4"]
    assert [m["id"] for m in merged["anthropic"]] == ["claude-sonnet-5"]


@pytest.mark.asyncio
async def test_get_or_fetch_models_all_empty_preserves_disk_cache(tmp_path, monkeypatch):
    cache_path = tmp_path / "models.json"
    previous = {"cerebras": [{"id": "gpt-oss-120b", "object": "model"}]}
    old_ts = datetime.now(UTC) - timedelta(hours=25)
    models_module.save_model_cache(cache_path, previous, fetched_at=old_ts)

    async def fake_fetch_all(providers=None):  # noqa: ARG001
        return {"cerebras": []}

    monkeypatch.setattr(models_module, "fetch_all_models", fake_fetch_all)

    merged, new_ts = await models_module.get_or_fetch_models(
        cache_path,
        force_refresh=True,
        previous=previous,
    )
    assert merged == previous
    assert new_ts > old_ts

    reloaded = models_module.load_model_cache(cache_path)
    assert reloaded is not None
    assert reloaded[0] == previous
    assert reloaded[1] == new_ts


@pytest.mark.asyncio
async def test_refresh_provider_models_fetches_only_named_provider_and_preserves_other_providers(tmp_path, monkeypatch):
    cache_path = tmp_path / "models.json"
    global_ts = datetime.now(UTC) - timedelta(hours=3)
    previous = {
        "openai": [{"id": "gpt-5-nano", "object": "model"}],
        "cerebras": [{"id": "gpt-oss-120b", "object": "model"}],
    }
    models_module.save_model_cache(cache_path, previous, fetched_at=global_ts)

    calls: list[object] = []

    async def fake_fetch_all(providers=None):
        calls.append(providers)
        return {
            "cerebras": [
                {"id": "gpt-oss-120b", "object": "model"},
                {"id": "inkling-2-small", "object": "model"},
            ]
        }

    monkeypatch.setattr(models_module, "fetch_all_models", fake_fetch_all)

    merged, refreshed_at = await models_module.refresh_provider_models(
        "cerebras",
        previous=previous,
        path=cache_path,
        fetched_at=global_ts,
    )
    assert calls == [("cerebras",)]
    assert [m["id"] for m in merged["openai"]] == ["gpt-5-nano"]
    assert [m["id"] for m in merged["cerebras"]] == ["gpt-oss-120b", "inkling-2-small"]
    assert refreshed_at > global_ts

    reloaded = models_module.load_model_cache(cache_path)
    assert reloaded is not None
    assert reloaded[1] == global_ts

    # Empty fresh fetch for the named provider preserves its previous list.
    async def fake_empty_fetch(providers=None):
        calls.append(providers)
        return {"cerebras": []}

    monkeypatch.setattr(models_module, "fetch_all_models", fake_empty_fetch)
    merged_after_fail, _ = await models_module.refresh_provider_models(
        "cerebras",
        previous=merged,
        path=cache_path,
        fetched_at=global_ts,
    )
    assert [m["id"] for m in merged_after_fail["cerebras"]] == ["gpt-oss-120b", "inkling-2-small"]


@pytest.mark.asyncio
async def test_discovery_endpoints_never_block_when_stale(monkeypatch):
    _setup_app_state(
        monkeypatch,
        {"cerebras": [{"id": "gpt-oss-120b", "object": "model"}]},
        datetime.now(UTC) - models_module.CACHE_MAX_AGE - timedelta(hours=1),
    )

    fetch_calls = 0

    async def fail_if_called(**kwargs):  # noqa: ARG001
        nonlocal fetch_calls
        fetch_calls += 1
        raise AssertionError("discovery endpoints without ?refresh=true must not fetch")

    monkeypatch.setattr(app_module, "get_or_fetch_models", fail_if_called)
    monkeypatch.setattr(app_module, "refresh_provider_models", fail_if_called)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_module.app),
        base_url="http://testserver",
    ) as client:
        all_resp = await client.get("/v1/models")
        prov_resp = await client.get("/v1/models/cerebras")
        one_resp = await client.get("/v1/models/cerebras/gpt-oss-120b")
        tags_resp = await client.get("/api/tags")
        show_resp = await client.post("/api/show", json={"name": "cerebras/gpt-oss-120b"})

    assert fetch_calls == 0
    assert all_resp.status_code == 200
    assert [m["id"] for m in all_resp.json()["data"]] == ["cerebras/gpt-oss-120b"]
    assert prov_resp.status_code == 200
    assert [m["id"] for m in prov_resp.json()["data"]] == ["gpt-oss-120b"]
    assert one_resp.status_code == 200
    assert one_resp.json()["id"] == "cerebras/gpt-oss-120b"
    assert tags_resp.status_code == 200
    assert [m["name"] for m in tags_resp.json()["models"]] == ["cerebras/gpt-oss-120b"]
    assert show_resp.status_code == 200
    assert show_resp.json()["model_info"]["id"] == "gpt-oss-120b"


@pytest.mark.asyncio
async def test_refresh_true_all_empty_preserves_models_and_advances_fetched_at(tmp_path, monkeypatch):
    cache_path = tmp_path / "models.json"
    monkeypatch.setenv("LLM_PROXY_MODELS_CACHE", str(cache_path))
    existing_ts = datetime.now(UTC) - models_module.CACHE_MAX_AGE - timedelta(minutes=1)
    previous = {"cerebras": [{"id": "gpt-oss-120b", "object": "model"}]}
    models_module.save_model_cache(cache_path, previous, fetched_at=existing_ts)
    _setup_app_state(monkeypatch, previous, existing_ts)

    async def fake_fetch_all(providers=None):  # noqa: ARG001
        return {"cerebras": []}

    monkeypatch.setattr(models_module, "fetch_all_models", fake_fetch_all)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_module.app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/v1/models?refresh=true")

    assert resp.status_code == 200
    assert [m["id"] for m in resp.json()["data"]] == ["cerebras/gpt-oss-120b"]
    assert app_module.app.state.provider_models_fetched_at > existing_ts


@pytest.mark.asyncio
async def test_concurrent_refresh_true_coalesces(monkeypatch):
    _setup_app_state(
        monkeypatch,
        {"cerebras": [{"id": "gpt-oss-120b", "object": "model"}]},
        datetime.now(UTC),
    )

    all_started = asyncio.Event()
    release_all = asyncio.Event()
    all_calls = 0

    async def slow_get_or_fetch(*, force_refresh: bool = False, previous=None):  # noqa: ARG001
        nonlocal all_calls
        all_calls += 1
        all_started.set()
        await release_all.wait()
        return (
            {
                "cerebras": [
                    {"id": "gpt-oss-120b", "object": "model"},
                    {"id": "inkling-2-small", "object": "model"},
                ]
            },
            datetime.now(UTC),
        )

    monkeypatch.setattr(app_module, "get_or_fetch_models", slow_get_or_fetch)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_module.app),
        base_url="http://testserver",
    ) as client:
        req1 = asyncio.create_task(client.get("/v1/models?refresh=true"))
        await all_started.wait()
        req2 = asyncio.create_task(client.get("/v1/models?refresh=true"))
        await asyncio.sleep(0)
        release_all.set()
        r1, r2 = await asyncio.gather(req1, req2)

    assert all_calls == 1
    assert [m["id"] for m in r1.json()["data"]] == ["cerebras/gpt-oss-120b", "cerebras/inkling-2-small"]
    assert [m["id"] for m in r2.json()["data"]] == ["cerebras/gpt-oss-120b", "cerebras/inkling-2-small"]

    # Concurrent single-provider ?refresh=true also coalesces.
    prov_started = asyncio.Event()
    release_prov = asyncio.Event()
    prov_calls = 0

    async def slow_refresh_provider(provider: str, *, previous=None, fetched_at=None):  # noqa: ARG001
        nonlocal prov_calls
        prov_calls += 1
        assert provider == "cerebras"
        prov_started.set()
        await release_prov.wait()
        return (
            {
                "cerebras": [
                    {"id": "gpt-oss-120b", "object": "model"},
                    {"id": "inkling-2-small", "object": "model"},
                    {"id": "qwen-3.8-27b", "object": "model"},
                ]
            },
            datetime.now(UTC),
        )

    monkeypatch.setattr(app_module, "refresh_provider_models", slow_refresh_provider)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_module.app),
        base_url="http://testserver",
    ) as client:
        p1 = asyncio.create_task(client.get("/v1/models/cerebras?refresh=true"))
        await prov_started.wait()
        p2 = asyncio.create_task(client.get("/v1/models/cerebras?refresh=true"))
        await asyncio.sleep(0)
        release_prov.set()
        pr1, pr2 = await asyncio.gather(p1, p2)

    assert prov_calls == 1
    assert [m["id"] for m in pr1.json()["data"]] == ["gpt-oss-120b", "inkling-2-small", "qwen-3.8-27b"]
    assert [m["id"] for m in pr2.json()["data"]] == ["gpt-oss-120b", "inkling-2-small", "qwen-3.8-27b"]


@pytest.mark.asyncio
async def test_provider_refresh_true_only_refreshes_that_provider(monkeypatch):
    _setup_app_state(
        monkeypatch,
        {
            "openai": [{"id": "gpt-5-nano", "object": "model"}],
            "cerebras": [{"id": "gpt-oss-120b", "object": "model"}],
        },
        datetime.now(UTC),
    )

    async def fail_full_refresh(**kwargs):  # noqa: ARG001
        raise AssertionError("single-provider refresh must not invoke get_or_fetch_models")

    prov_calls: list[str] = []

    async def fake_refresh_provider(provider: str, *, previous=None, fetched_at=None):  # noqa: ARG001
        prov_calls.append(provider)
        return (
            {
                **previous,
                "cerebras": [
                    {"id": "gpt-oss-120b", "object": "model"},
                    {"id": "inkling-2-small", "object": "model"},
                ],
            },
            datetime.now(UTC),
        )

    monkeypatch.setattr(app_module, "get_or_fetch_models", fail_full_refresh)
    monkeypatch.setattr(app_module, "refresh_provider_models", fake_refresh_provider)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app_module.app),
        base_url="http://testserver",
    ) as client:
        resp = await client.get("/v1/models/cerebras?refresh=true")

    assert prov_calls == ["cerebras"]
    assert resp.status_code == 200
    assert [m["id"] for m in resp.json()["data"]] == ["gpt-oss-120b", "inkling-2-small"]


@pytest.mark.asyncio
async def test_periodic_refresh_loop_runs_when_due_and_skips_if_fresh(monkeypatch):
    stale_ts = datetime.now(UTC) - models_module.CACHE_MAX_AGE - timedelta(minutes=5)
    _setup_app_state(
        monkeypatch,
        {"cerebras": [{"id": "gpt-oss-120b", "object": "model"}]},
        stale_ts,
    )

    refresh_calls = 0

    async def fake_refresh_models(app):
        nonlocal refresh_calls
        refresh_calls += 1
        app.state.provider_models_fetched_at = datetime.now(UTC)

    sleep_calls = 0

    async def fake_sleep(seconds: float):
        nonlocal sleep_calls
        sleep_calls += 1
        assert seconds >= 60.0
        if sleep_calls == 2:
            # Simulate an out-of-band refresh before waking on the 2nd iteration.
            app_module.app.state.provider_models_fetched_at = datetime.now(UTC)
        elif sleep_calls >= 3:
            raise asyncio.CancelledError

    monkeypatch.setattr(app_module, "_refresh_models", fake_refresh_models)
    monkeypatch.setattr(app_module.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await app_module._refresh_models_periodically(app_module.app)

    assert refresh_calls == 1
    assert sleep_calls == 3


def test_openrouter_alias_resolves_to_its_target_and_keeps_the_variant():
    target = {"slug": "z-ai/glm-5.3", "name": "Z.ai: GLM 5.3"}
    parse = models_module._parse_openrouter_model
    assert parse({"id": "~z-ai/glm-latest", "alias_target": target})["resolves_to"] == "z-ai/glm-5.3"
    assert parse({"id": "~z-ai/glm-latest:free", "alias_target": target})["resolves_to"] == "z-ai/glm-5.3:free"
    assert "resolves_to" not in parse({"id": "z-ai/glm-5.3"})
    assert "resolves_to" not in parse({"id": "z-ai/glm-5.3", "alias_target": None})


OPENROUTER_LIST = [
    {"id": "anthropic/claude-opus-5.6"},
    {"id": "anthropic/claude-opus-5.6:batch"},
    {"id": "anthropic/claude-opus-4.1"},
    {"id": "~anthropic/claude-opus-latest", "resolves_to": "anthropic/claude-opus-5.6"},
    {"id": "deepseek/deepseek-v4-pro-0813"},
    {"id": "deepseek/deepseek-v4.1-flash-1214"},
    {"id": "deepseek/deepseek-v3.2"},
    {"id": "moonshotai/kimi-k3"},
    {"id": "moonshotai/kimi-k2.6"},
    {"id": "google/gemini-3.8-flash"},
    {"id": "openai/gpt-oss-120b"},
    {"id": "~z-ai/glm-latest", "resolves_to": "z-ai/glm-5.4"},
]
DIRECT_LISTS = {
    "anthropic": [{"id": "claude-opus-5-6"}, {"id": "opus", "resolves_to": "claude-opus-5-5"}],
    "deepseek": [{"id": "deepseek-flash", "name": "DeepSeek-V4.1-Flash"}, {"id": "deepseek-v4-pro"}],
    "moonshot": [{"id": "kimi-k3"}],
    # Hosts it, but isn't its maker.
    "cerebras": [{"id": "gpt-oss-120b"}],
}


def test_without_openrouter_duplicates():
    models = {"openrouter": OPENROUTER_LIST, **DIRECT_LISTS}

    def left(**kwargs) -> list[str]:
        result = models_module.without_openrouter_duplicates(models, **kwargs)
        assert {k: v for k, v in result.items() if k != "openrouter"} == DIRECT_LISTS
        return [m["id"] for m in result["openrouter"]]

    kept = [
        "anthropic/claude-opus-4.1",
        "deepseek/deepseek-v3.2",
        "moonshotai/kimi-k2.6",
        "google/gemini-3.8-flash",
        "openai/gpt-oss-120b",
        "~z-ai/glm-latest",
    ]
    assert left() == kept
    assert len([i for i in left(unusable=("anthropic",)) if "anthropic/" in i]) == 4
    assert models_module.without_openrouter_duplicates(DIRECT_LISTS) == DIRECT_LISTS
    # Gemini's list, where ids start with "models/".
    models["gemini"] = [{"id": "models/gemini-3.8-flash"}]
    assert "google/gemini-3.8-flash" not in [m["id"] for m in models_module.without_openrouter_duplicates(models)["openrouter"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("token_error", [None, "no token"])
async def test_listings_show_alias_targets_and_hide_duplicates(monkeypatch, token_error):
    _setup_app_state(monkeypatch, {"openrouter": OPENROUTER_LIST, **DIRECT_LISTS}, datetime.now(UTC))

    async def config_error():
        return token_error

    monkeypatch.setattr(app_module.claude_code, "config_error", config_error)
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app_module.app), base_url="http://testserver") as client:
        everything = {m["id"]: m for m in (await client.get("/v1/models")).json()["data"]}
        tags = [m["name"] for m in (await client.get("/api/tags")).json()["models"]]
        openrouter = (await client.get("/v1/models/openrouter")).json()["data"]
        hidden = await client.get("/v1/models/openrouter/~anthropic/claude-opus-latest")

    assert list(everything) == tags
    assert "openrouter/moonshotai/kimi-k3" not in everything
    # Without a Claude Code token the direct models can't be used, so OpenRouter's stay.
    assert ("openrouter/anthropic/claude-opus-5.6" in everything) == (token_error is not None)
    # Prefixed like the ids, so the target can be requested.
    assert everything["openrouter/~z-ai/glm-latest"]["resolves_to"] == "openrouter/z-ai/glm-5.4"
    assert everything["anthropic/opus"]["resolves_to"] == "anthropic/claude-opus-5-5"
    # The provider's own list is complete, with ids as that provider gives them.
    assert openrouter == OPENROUTER_LIST
    assert hidden.json()["resolves_to"] == "openrouter/anthropic/claude-opus-5.6"


@pytest.fixture
def local_server(monkeypatch):
    """An open server on the network, with one model and one alias allowed."""
    for var in ("LOCAL_API_KEY", "LOCAL_AUTH_HEADER", "LOCAL_AUTH_PREFIX", "LOCAL_AUTH_QUERY"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("LOCAL_BASE_URL", "http://gpu-box:8080/v1")
    monkeypatch.setenv("LOCAL_MODELS", "glm-5.3-flash, local/plain")
    get_provider_config.cache_clear()
    yield
    get_provider_config.cache_clear()


@pytest.mark.asyncio
async def test_local_models_and_aliases_need_no_key(local_server):
    items = [
        {
            "id": "llm_glm-5.3-flash-pp",
            "name": "GLM-5.3 Flash",
            "context_length": 262144,
            "meta": {"llamaswap": {"aliases": ["glm-5.3-flash"]}},
        },
        {"id": "embed_bge-m3", "meta": {"llamaswap": {}}},
        {"id": "plain"},
    ]

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "http://gpu-box:8080/v1/models"
        assert "authorization" not in request.headers
        return httpx.Response(200, json={"data": items})

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        models = await models_module.fetch_models("local", client)

    assert models == [
        {
            "id": "glm-5.3-flash",
            "object": "model",
            "name": "GLM-5.3 Flash",
            "context_length": 262144,
            "resolves_to": "llm_glm-5.3-flash-pp",
        },
        {"id": "plain", "object": "model"},
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("path", "body"),
    [
        ("chat/completions", {"messages": [{"role": "user", "content": "hi"}]}),
        ("embeddings", {"input": "hi"}),
        ("systemone", {"state": "hi", "questions": {"q": {"type": "noul"}}}),
    ],
)
async def test_only_allowed_local_models_reach_the_server(monkeypatch, local_server, path, body):
    """Any request for another model could make the server unload the one in use."""
    sent = []

    def upstream(request: httpx.Request) -> httpx.Response:
        sent.append(json.loads(request.content)["model"])
        return httpx.Response(200, json={"object": "list" if path == "embeddings" else "chat.completion", "data": [], "choices": []})

    async def no_trace(**kwargs):  # noqa: ARG001
        return None

    monkeypatch.setattr(app_module, "record_trace", no_trace)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app_module.app), base_url="http://testserver") as client,
    ):
        monkeypatch.setattr(app_module.app.state, "http_client", upstream_client, raising=False)
        for model, expected in (("embed_bge-m3", 404), ("llm_glm-5.3-flash-pp", 404), ("GLM-5.3-flash", 404), ("glm-5.3-flash", 200)):
            response = await client.post(f"/v1/{path}", json={"model": f"local/{model}", "cache": False, **body})
            assert response.status_code == expected, response.text
    assert sent == ["glm-5.3-flash"]


@pytest.mark.asyncio
async def test_systemone_forwards_the_questions_and_records_tokens(monkeypatch, local_server):
    body = {"state": {"order": 1182}, "questions": {"urgent": {"type": "noul", "instructions": "Reply today?"}}}
    answer = {"model": "plain", "answers": {"urgent": {"type": "noul", "noul": 0.75}}, "usage": {"input_tokens": 82, "output_tokens": 0}}
    traces, sent = [], []

    def upstream(request: httpx.Request) -> httpx.Response:
        sent.append((str(request.url), json.loads(request.content)))
        return httpx.Response(200, json=answer)

    async def record(**kwargs):
        traces.append(kwargs)

    monkeypatch.setattr(app_module, "record_trace", record)
    async with (
        httpx.AsyncClient(transport=httpx.MockTransport(upstream)) as upstream_client,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=app_module.app), base_url="http://testserver") as client,
    ):
        monkeypatch.setattr(app_module.app.state, "http_client", upstream_client, raising=False)
        response = await client.post("/v1/systemone", json={"model": "local/plain", "cache": False, **body})
        other_provider = await client.post("/v1/systemone", json={"model": "openai/gpt-5-nano", **body})

    assert (response.status_code, response.json()) == (200, answer)
    assert sent == [("http://gpu-box:8080/v1/systemone", {"model": "plain", **body})]
    assert (traces[0]["tok_in"], traces[0]["tok_out"]) == (82, 0)
    assert other_provider.status_code == 400
    assert traces[1]["status_code"] == 400


@pytest.mark.asyncio
async def test_provider_config_error_names_the_missing_variable(monkeypatch, local_server):
    assert await app_module._provider_config_error("local") is None
    monkeypatch.setenv("LOCAL_MODELS", " , ")
    get_provider_config.cache_clear()
    assert await app_module._provider_config_error("local") == "LOCAL_MODELS is not set"
    for var in ("LOCAL_BASE_URL", "MOONSHOT_API_KEY", "GEMINI_API_KEY", "GOOGLE_API_KEY"):
        monkeypatch.delenv(var, raising=False)
    get_provider_config.cache_clear()
    assert await app_module._provider_config_error("local") == "LOCAL_BASE_URL is not set"
    assert await app_module._provider_config_error("moonshot") == "MOONSHOT_API_KEY is not set"
    assert await app_module._provider_config_error("gemini") == "GEMINI_API_KEY or GOOGLE_API_KEY is not set"
