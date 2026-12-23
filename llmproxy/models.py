import asyncio
import json
import logging
from collections.abc import Collection
from datetime import UTC, datetime, timedelta
from os import getenv
from pathlib import Path
from typing import Any

import anyio
import httpx
from google import genai

from .constants import PACKAGE_NAME
from .providers import PROVIDERS, ProviderConfig, build_auth, get_provider_config

LOGGER = logging.getLogger(PACKAGE_NAME)
CACHE_MAX_AGE = timedelta(hours=24)
DEFAULT_CACHE_PATH = Path("./llmproxy_models.json")
FETCH_TIMEOUT_S = 30.0
MODELS_DEV_URL = "https://models.dev/api.json"

# type alias for a single provider's model list
ModelList = list[dict[str, Any]]

# maps llmproxy provider names to models.dev top-level keys
_MODELS_DEV_PROVIDERS: dict[str, str] = {
    "openai": "openai",
    "anthropic": "anthropic",
    "gemini": "google",
    "cerebras": "cerebras",
    "perplexity": "perplexity",
    "moonshot": "moonshotai",
}

PERPLEXITY_MODELS: ModelList = [
    {"id": "sonar", "object": "model"},
    {"id": "sonar-pro", "object": "model"},
    {"id": "sonar-reasoning-pro", "object": "model"},
]

# anthropic runs through Claude Code, which has no model-listing call and needs
# no API key: its list is models.dev's Anthropic models plus the CLI's aliases.
ANTHROPIC = "anthropic"
CLAUDE_CODE_ALIASES = ("default", "fable", "opus", "sonnet", "haiku", "opus[1m]", "sonnet[1m]")


def _unix_to_iso(ts: int | float | None) -> str | None:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, tz=UTC).isoformat()


def _model_entry(id: str, **extra: Any) -> dict[str, Any]:
    """Build a normalised model dict, dropping None values."""
    entry: dict[str, Any] = {"id": id, "object": "model"}
    for key, val in extra.items():
        if val is not None:
            entry[key] = val
    return entry


def _list_gemini_models_sync(api_key: str) -> ModelList:
    client = genai.Client(api_key=api_key)
    models: ModelList = []
    for m in client.models.list():
        models.append(
            _model_entry(
                m.name,
                display_name=getattr(m, "display_name", None),
                description=getattr(m, "description", None),
                input_token_limit=getattr(m, "input_token_limit", None),
                output_token_limit=getattr(m, "output_token_limit", None),
            )
        )
    return sorted(models, key=lambda m: m["id"])


async def _fetch_gemini(api_key: str) -> ModelList:
    return await anyio.to_thread.run_sync(lambda: _list_gemini_models_sync(api_key))


def _parse_openrouter_model(item: dict[str, Any]) -> dict[str, Any]:
    pricing = item.get("pricing") or {}
    arch = item.get("architecture") or {}
    return _model_entry(
        item["id"],
        name=item.get("name"),
        created=_unix_to_iso(item.get("created")),
        description=item.get("description"),
        context_length=item.get("context_length"),
        pricing_prompt=pricing.get("prompt"),
        pricing_completion=pricing.get("completion"),
        modality=arch.get("modality"),
    )


def _parse_openai_model(item: dict[str, Any]) -> dict[str, Any]:
    return _model_entry(
        item["id"],
        created=_unix_to_iso(item.get("created")),
        owned_by=item.get("owned_by"),
    )


async def _fetch_openai_format(
    client: httpx.AsyncClient,
    config: ProviderConfig,
    *,
    parser: Any = _parse_openai_model,
    extra_headers: dict[str, str] | None = None,
) -> ModelList:
    url = f"{config.base_url.rstrip('/')}/models"
    headers, params = build_auth(config)
    if extra_headers:
        headers.update(extra_headers)

    response = await client.get(url, headers=headers or None, params=params or None)
    response.raise_for_status()
    data = response.json()
    models = [parser(item) for item in data.get("data", [])]
    return sorted(models, key=lambda m: m["id"])


def anthropic_models(models_dev: dict) -> ModelList:
    """models.dev's Anthropic models, then the Claude Code aliases (``opus``, ``sonnet[1m]``...)."""
    provider_models = (models_dev.get(_MODELS_DEV_PROVIDERS[ANTHROPIC]) or {}).get("models")
    models: ModelList = []
    if isinstance(provider_models, dict):
        for model_id, info in provider_models.items():
            info = info if isinstance(info, dict) else {}
            models.append(
                _model_entry(
                    model_id,
                    display_name=info.get("name"),
                    created=info.get("release_date"),
                    status=info.get("status"),
                )
            )
    models.sort(key=lambda m: m["id"])
    models.extend(_model_entry(alias, display_name="Claude Code alias") for alias in CLAUDE_CODE_ALIASES)
    return models


async def fetch_models(name: str, client: httpx.AsyncClient) -> ModelList:
    if name == ANTHROPIC:
        return anthropic_models(await _fetch_models_dev(client))

    config = get_provider_config(name)
    if not config.api_key:
        return []

    if name == "gemini":
        return await _fetch_gemini(config.api_key)

    if name == "perplexity":
        return list(PERPLEXITY_MODELS)

    if not config.base_url:
        return []

    if name == "openrouter":
        return await _fetch_openai_format(client, config, parser=_parse_openrouter_model)

    # openai, cerebras, deepseek, moonshot — standard OpenAI format
    return await _fetch_openai_format(client, config)


async def _fetch_models_dev(client: httpx.AsyncClient) -> dict:
    """Fetch the models.dev registry. Returns {} on failure."""
    try:
        resp = await client.get(MODELS_DEV_URL)
        resp.raise_for_status()
        return resp.json()
    except Exception as exception:  # noqa: BLE001
        LOGGER.warning("Failed to fetch models.dev: %s", exception)
        return {}


def _build_context_lookup(
    models_dev: dict,
) -> dict[str, dict[str, dict[str, int]]]:
    """Build {llmproxy_provider: {model_id: {"context": N, "output": N}}}."""
    lookup: dict[str, dict[str, dict[str, int]]] = {}
    for local_name, dev_key in _MODELS_DEV_PROVIDERS.items():
        provider_data = models_dev.get(dev_key)
        if not provider_data:
            continue
        provider_models = provider_data.get("models")
        if not isinstance(provider_models, dict):
            continue
        entries: dict[str, dict[str, int]] = {}
        for mid, m in provider_models.items():
            limits = m.get("limit") or {} if isinstance(m, dict) else {}
            info: dict[str, int] = {}
            if isinstance(limits.get("context"), int):
                info["context"] = limits["context"]
            if isinstance(limits.get("output"), int):
                info["output"] = limits["output"]
            if info:
                entries[mid] = info
        if entries:
            lookup[local_name] = entries
    return lookup


def _enrich_models(
    results: dict[str, ModelList],
    lookup: dict[str, dict[str, dict[str, int]]],
) -> None:
    """Add context_length / max_output_tokens to model entries in-place."""
    for provider, models in results.items():
        provider_lookup = lookup.get(provider, {})
        for entry in models:
            # OpenRouter already provides context_length — skip
            if "context_length" in entry:
                continue

            # Gemini: use SDK-provided input_token_limit if available
            if provider == "gemini" and "input_token_limit" in entry:
                entry["context_length"] = entry["input_token_limit"]
                continue

            # look up in models.dev data
            model_id = entry.get("id", "")
            # Gemini model IDs are prefixed with "models/"
            if provider == "gemini":
                model_id = model_id.removeprefix("models/")
            info = provider_lookup.get(model_id)
            if not info:
                continue
            if "context" in info:
                entry["context_length"] = info["context"]
            if "output" in info and "max_output_tokens" not in entry:
                entry["max_output_tokens"] = info["output"]


async def fetch_all_models(providers: Collection[str] | None = None) -> dict[str, ModelList]:
    target_providers = PROVIDERS if providers is None else tuple(p for p in PROVIDERS if p in providers)
    async with httpx.AsyncClient(timeout=FETCH_TIMEOUT_S) as client:
        # Determine which providers have keys configured (anthropic needs none).
        names: list[str] = []
        for name in target_providers:
            config = get_provider_config(name)
            if name != ANTHROPIC and not config.api_key:
                LOGGER.info("Skipping model fetch for %s (no API key)", name)
                continue
            names.append(name)

        async def _safe_fetch(name: str) -> tuple[str, ModelList]:
            try:
                models = await fetch_models(name, client)
                LOGGER.info("Fetched %d models for %s", len(models), name)
                return name, models
            except Exception as exception:  # noqa: BLE001
                LOGGER.warning("Failed to fetch models for %s: %s", name, exception)
                return name, []

        # Fetch selected providers (+ models.dev if any selected provider uses it) concurrently.
        # anthropic's list is built from models.dev afterwards rather than fetched.
        provider_tasks = [_safe_fetch(n) for n in names if n != ANTHROPIC]
        if any(n in _MODELS_DEV_PROVIDERS for n in names):
            all_results = await asyncio.gather(*provider_tasks, _fetch_models_dev(client))
            models_dev = all_results[-1]
            fetched: dict[str, ModelList] = dict(all_results[:-1])
        else:
            all_results = await asyncio.gather(*provider_tasks)
            models_dev = {}
            fetched = dict(all_results)
        if ANTHROPIC in names:
            fetched[ANTHROPIC] = anthropic_models(models_dev)
            LOGGER.info("Listed %d models for %s (models.dev + Claude Code aliases)", len(fetched[ANTHROPIC]), ANTHROPIC)
        results: dict[str, ModelList] = {n: fetched[n] for n in names}

        lookup = _build_context_lookup(models_dev)
        _enrich_models(results, lookup)
    return results


def _merge_models(
    previous: dict[str, ModelList] | None,
    fresh: dict[str, ModelList],
) -> dict[str, ModelList]:
    """Keep the previous list for any provider whose fresh fetch came back empty.

    Providers absent from ``fresh`` (no API key any more) are dropped.
    """
    if not previous:
        return fresh
    merged: dict[str, ModelList] = {}
    for name, models in fresh.items():
        if not models and previous.get(name):
            LOGGER.warning("Empty model list for %s; keeping the previous %d models", name, len(previous[name]))
            merged[name] = previous[name]
        else:
            merged[name] = models
    return merged


def _cache_path() -> Path:
    raw = getenv("LLM_PROXY_MODELS_CACHE")
    if raw:
        return Path(raw)
    return DEFAULT_CACHE_PATH


def load_model_cache(path: Path) -> tuple[dict[str, ModelList], datetime] | None:
    if not path.is_file():
        return None
    try:
        data = json.loads(path.read_text())
    except json.JSONDecodeError, OSError:
        return None

    fetched_at = data.get("fetched_at")
    if not fetched_at:
        return None

    try:
        ts = datetime.fromisoformat(fetched_at)
    except ValueError:
        return None

    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=UTC)

    if datetime.now(UTC) - ts >= CACHE_MAX_AGE:
        return None

    providers = data.get("providers")
    if not isinstance(providers, dict):
        return None

    results: dict[str, ModelList] = {}
    for name, models in providers.items():
        if isinstance(models, list):
            results[name] = models
    return (results, ts) if any(results.values()) else None


def save_model_cache(
    path: Path,
    results: dict[str, ModelList],
    *,
    fetched_at: datetime | None = None,
) -> None:
    data = {
        "fetched_at": (fetched_at or datetime.now(UTC)).isoformat(),
        "providers": results,
    }
    try:
        path.write_text(json.dumps(data, indent=2) + "\n")
    except OSError as exception:
        LOGGER.warning("Failed to write model cache: %s", exception)


async def get_or_fetch_models(
    path: Path | None = None,
    *,
    force_refresh: bool = False,
    previous: dict[str, ModelList] | None = None,
) -> tuple[dict[str, ModelList], datetime]:
    if path is None:
        path = _cache_path()

    if not force_refresh:
        cached = load_model_cache(path)
        if cached is not None:
            LOGGER.info("Using cached model list (from %s)", path)
            return cached

    LOGGER.info("Fetching provider model lists...")
    results = _merge_models(previous, await fetch_all_models())
    now = datetime.now(UTC)
    if any(results.values()):
        save_model_cache(path, results, fetched_at=now)
    return results, now


async def refresh_provider_models(
    provider: str,
    *,
    previous: dict[str, ModelList] | None = None,
    path: Path | None = None,
    fetched_at: datetime | None = None,
) -> tuple[dict[str, ModelList], datetime]:
    """Fetch models for a single *provider* and merge into *previous*."""
    LOGGER.info("Fetching model list for %s...", provider)
    fresh = await fetch_all_models(providers=(provider,))
    merged = dict(previous or {})
    if provider in fresh:
        if not fresh[provider] and merged.get(provider):
            LOGGER.warning(
                "Empty model list for %s; keeping the previous %d models",
                provider,
                len(merged[provider]),
            )
        else:
            merged[provider] = fresh[provider]
    else:
        merged.pop(provider, None)

    now = datetime.now(UTC)
    if any(merged.values()):
        save_model_cache(path or _cache_path(), merged, fetched_at=fetched_at or now)
    return merged, now
