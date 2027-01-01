import asyncio
import codecs
import json
import logging
import re
import time
import uuid
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from os import getenv
from types import EllipsisType
from typing import Any

import httpx
from fastapi import FastAPI, Request, status
from fastapi.responses import JSONResponse, StreamingResponse

from . import __version__, cache_settings, claude_code
from .balances import router as balances_router
from .brave import brave_status
from .brave import router as brave_router
from .errors import error_response
from .db import (
    DB_URL,
    init_db,
    redact_db_url,
    test_db_connectivity,
)
from .gemini import (
    build_gemini_config,
    build_gemini_contents,
    generate_gemini_embedding,
    generate_gemini_response,
    stream_gemini_response,
)
from .openai import (
    build_openai_done_chunk,
    build_openai_embedding_response,
    build_openai_response,
    build_openai_stream_chunk,
    usage_to_openai,
)
from .models import CACHE_MAX_AGE, get_or_fetch_models, refresh_provider_models, without_openrouter_duplicates
from .providers import (
    LOCAL,
    PROVIDERS,
    build_auth,
    build_chat_url,
    build_embeddings_url,
    build_systemone_url,
    get_provider_config,
    parse_model,
)
from .rest import log_rest_upstreams, rest_status
from .rest import router as rest_router
from .speed import router as speed_router
from .ratelimit import CerebrasRateLimiter, GeminiRateLimiter, OpenAIRateLimiter, RateLimiter, estimate_tokens
from .tokens import warm_in_background as warm_tokenizer
from .retry import (
    MAX_RETRIES,
    RETRYABLE_STATUSES,
    compute_delay,
    parse_gemini_retry_after,
    parse_retry_after,
)
from .schemas import ChatCompletionRequest, EmbeddingRequest, OllamaShowRequest, SystemOneRequest
from .tracing import (
    _build_cache_key,
    lookup_idempotency,
    lookup_response_cache,
    record_cache_hit,
    record_trace,
    trace_stats,
)
from .utility import log_validation_results
from .validation import ProviderStatus, get_or_validate
from .constants import PACKAGE_NAME

TIMEOUT_S = float(getenv("LLM_PROXY_TIMEOUT_S", "900"))
MAX_IDEMPOTENCY_KEY_LEN = 256
# OpenAI prompt caching (GPT-5.6 and later): "implicit" (OpenAI's default)
# writes every prompt of 1,024+ tokens to the cache at 1.25x the input rate;
# "explicit" writes only up to breakpoints the client marks, so with none
# marked nothing is written or charged extra. When set, the mode is added to
# OpenAI chat requests that don't choose one. Unset: requests go as sent.
OPENAI_PROMPT_CACHE_MODES = {"implicit", "explicit"}
# gpt-<major>[.<minor>] at the start of a model id; older models answer 400
# "prompt_cache_options is not supported on this model".
_GPT_VERSION_RE = re.compile(r"^gpt-(\d+)(?:\.(\d+))?(?:-|$)")
LOGGER = logging.getLogger(PACKAGE_NAME)

gemini_rate_limiter = GeminiRateLimiter()
openai_rate_limiter = OpenAIRateLimiter()
cerebras_rate_limiter = CerebrasRateLimiter()


async def _refresh_models(
    app: FastAPI,
    *,
    requested_at: datetime | None = None,
    provider: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    """Refresh all provider models or a single *provider*, coalescing concurrent callers."""
    state = app.state
    async with state.provider_models_lock:
        if provider is None:
            if requested_at is not None and state.provider_models_fetched_at >= requested_at:
                return state.provider_models
            fresh, ts = await get_or_fetch_models(force_refresh=True, previous=state.provider_models)
            state.provider_models = fresh
            state.provider_models_fetched_at = ts
            return fresh

        candidates = [
            t
            for t in (
                state.provider_models_fetched_at,
                state.provider_models_provider_refreshed_at.get(provider),
            )
            if t is not None
        ]
        last_refreshed = max(candidates, default=None)
        if requested_at is not None and last_refreshed is not None and last_refreshed >= requested_at:
            return state.provider_models
        merged, refreshed_at = await refresh_provider_models(
            provider,
            previous=state.provider_models,
            fetched_at=state.provider_models_fetched_at,
        )
        state.provider_models = merged
        state.provider_models_provider_refreshed_at[provider] = refreshed_at
        return merged


async def _refresh_models_periodically(app: FastAPI) -> None:
    """Keep app.state.provider_models fresh in the background once CACHE_MAX_AGE elapses."""
    while True:
        age = datetime.now(UTC) - app.state.provider_models_fetched_at
        await asyncio.sleep(max((CACHE_MAX_AGE - age).total_seconds(), 60.0))
        if datetime.now(UTC) - app.state.provider_models_fetched_at < CACHE_MAX_AGE:
            continue
        try:
            await _refresh_models(app)
        except Exception:  # noqa: BLE001
            LOGGER.exception("Periodic model refresh failed")


@asynccontextmanager
async def lifespan(app: FastAPI):
    print(f"LLM_PROXY_DB_URL={redact_db_url(DB_URL)}")
    await test_db_connectivity()
    await init_db()
    await claude_code.startup()
    provider_status = await get_or_validate()
    app.state.provider_status = provider_status
    log_validation_results(provider_status)
    log_rest_upstreams()
    await cache_settings.save()
    log_openai_prompt_cache_mode()
    provider_models, models_fetched_at = await get_or_fetch_models()
    app.state.provider_models = provider_models
    app.state.provider_models_fetched_at = models_fetched_at
    app.state.provider_models_provider_refreshed_at = {}
    app.state.provider_models_lock = asyncio.Lock()
    refresh_task = asyncio.create_task(_refresh_models_periodically(app))
    # Pass-through token counts need tiktoken's vocabulary, a download on first use.
    warm_tokenizer()
    try:
        async with httpx.AsyncClient(timeout=TIMEOUT_S) as client:
            app.state.http_client = client
            yield
    finally:
        refresh_task.cancel()
        with suppress(asyncio.CancelledError):
            await refresh_task


app = FastAPI(title="llm-proxy", lifespan=lifespan)
app.include_router(brave_router)
app.include_router(rest_router)
app.include_router(claude_code.router)
app.include_router(speed_router)
app.include_router(balances_router)


@app.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@app.get("/status")
async def provider_status(request: Request) -> dict:
    results: dict[str, ProviderStatus] = request.app.state.provider_status
    response: dict = {"providers": {name: {"ok": s.ok, "detail": s.detail} for name, s in results.items()}}
    # Checked per call: the dashboard can save a token after startup validation ran.
    ok, detail = await claude_code.provider_check()
    response["providers"][claude_code.PROVIDER] = {"ok": ok, "detail": detail}
    response["claude_code"] = await claude_code.status_report()
    response["brave"] = brave_status()
    response["rest"] = rest_status()
    if trace_stats.trace_failures or trace_stats.cache_hit_failures:
        response["trace_errors"] = {
            "trace_failures": trace_stats.trace_failures,
            "cache_hit_failures": trace_stats.cache_hit_failures,
        }
    return response


@app.get("/version")
async def version() -> dict[str, str]:
    return {"version": __version__}


@app.get("/props")
@app.get("/v1/props")
async def props() -> dict:
    return {
        "total_slots": 1,
        "chat_template": "",
        "default_generation_settings": {},
    }


async def _get_provider_models(
    request: Request,
    *,
    refresh: bool = False,
    provider: str | None = None,
) -> dict[str, list[dict[str, Any]]]:
    if not refresh:
        return request.app.state.provider_models
    requested_at = datetime.now(UTC)
    return await _refresh_models(request.app, requested_at=requested_at, provider=provider)


def _prefixed(provider: str, model: dict[str, Any]) -> dict[str, Any]:
    """A model with its ids as clients send them: ``provider/model``."""
    entry = {**model, "id": f"{provider}/{model['id']}", "owned_by": provider}
    if target := model.get("resolves_to"):
        entry["resolves_to"] = f"{provider}/{target}"
    return entry


async def _choices(models: dict[str, list[dict[str, Any]]]) -> dict[str, list[dict[str, Any]]]:
    """The lists across providers leave out OpenRouter's copy of a model its maker's own API offers here.

    ``/v1/models/openrouter`` still has them all, and they can still be requested.
    """
    # anthropic is listed even without a token, but can't be used then.
    unusable = (claude_code.PROVIDER,) if await claude_code.config_error() else ()
    return without_openrouter_duplicates(models, unusable=unusable)


@app.get("/api/tags")
async def ollama_tags(request: Request) -> dict:
    models = await _choices(request.app.state.provider_models)
    tags = []
    for provider, model_list in models.items():
        for m in model_list:
            tags.append(
                {
                    "name": f"{provider}/{m['id']}",
                    "model": f"{provider}/{m['id']}",
                    "modified_at": m.get("created", ""),
                }
            )
    return {"models": tags}


@app.post("/api/show")
async def ollama_show(request: Request, payload: OllamaShowRequest) -> JSONResponse:
    model_name = payload.name or payload.model or ""
    provider, upstream_model = parse_model(model_name)
    models = request.app.state.provider_models
    for m in models.get(provider, []):
        if m["id"] == upstream_model:
            return JSONResponse(
                content={
                    "modelfile": "",
                    "parameters": "",
                    "template": "",
                    "details": {"family": provider, "format": "gguf"},
                    "model_info": m,
                }
            )
    return JSONResponse(
        status_code=404,
        content={"error": f"model '{model_name}' not found"},
    )


def _filter_by_created(models: list[dict], after: str | None) -> list[dict]:
    if not after:
        return models
    return [m for m in models if m.get("created", "") >= after]


@app.get("/v1/models/{provider}/{model_id:path}")
async def get_model(provider: str, model_id: str, request: Request) -> JSONResponse:
    provider = provider.lower()
    if provider not in PROVIDERS:
        return JSONResponse(
            status_code=404,
            content={"error": {"message": f"Unknown provider: {provider}"}},
        )
    models = request.app.state.provider_models
    for m in models.get(provider, []):
        if m["id"] == model_id:
            return JSONResponse(content=_prefixed(provider, m))
    return JSONResponse(
        status_code=404,
        content={"error": {"message": f"Model not found: {provider}/{model_id}"}},
    )


@app.get("/v1/models/{provider}")
async def list_models(
    provider: str,
    request: Request,
    after: str | None = None,
    refresh: bool = False,
) -> JSONResponse:
    provider = provider.lower()
    if provider not in PROVIDERS:
        return JSONResponse(
            status_code=404,
            content={"error": {"message": f"Unknown provider: {provider}"}},
        )
    models = await _get_provider_models(request, refresh=refresh, provider=provider)
    data = _filter_by_created(models.get(provider, []), after)
    return JSONResponse(content={"object": "list", "data": data})


@app.get("/api/v1/models")
@app.get("/v1/models")
async def list_all_models(
    request: Request,
    after: str | None = None,
    refresh: bool = False,
) -> JSONResponse:
    models = await _choices(await _get_provider_models(request, refresh=refresh))
    data = [_prefixed(provider, m) for provider, model_list in models.items() for m in _filter_by_created(model_list, after)]
    return JSONResponse(content={"object": "list", "data": data})


def _filter_response_headers(headers: httpx.Headers, *, include_content_encoding: bool = True) -> dict[str, str]:
    excluded = {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailers",
        "transfer-encoding",
        "upgrade",
        "content-length",
    }
    if not include_content_encoding:
        excluded.add("content-encoding")
    return {key: value for key, value in headers.items() if key.lower() not in excluded}


async def _trace_error_response(
    *,
    request_id: str,
    provider: str,
    model: str,
    started: float,
    trace_payload: dict | None,
    idempotency_key: str | None,
    http_status: int,
    message: str,
    error: str | None = None,
    record_status: int | None | EllipsisType = ...,
) -> JSONResponse:
    """Record an error trace and return the matching error response.

    ``record_status`` defaults to ``http_status``; pass ``None`` explicitly for
    upstream failures where no HTTP status was received from the provider.
    """
    await record_trace(
        request_id=request_id,
        provider=provider,
        model=model,
        status_code=http_status if record_status is ... else record_status,
        latency_ms=round((time.perf_counter() - started) * 1000),
        request_payload=trace_payload,
        response_payload=None,
        error=error or message,
        idempotency_key=idempotency_key,
    )
    return error_response(http_status, message, request_id)


async def _provider_config_error(provider: str) -> str | None:
    """Return a config-error detail string if *provider* isn't usable, else None."""
    if provider == claude_code.PROVIDER:
        return await claude_code.config_error()
    missing = get_provider_config(provider).missing
    return f"{missing} is not set" if missing else None


async def _serve_cached_response(
    cached: Any,
    *,
    provider: str,
    model: str,
    cache_type: str,
    want_list: bool,
    trace_payload: dict,
) -> JSONResponse | None:
    """Serve a cached trace if it is valid for this endpoint, else None.

    ``want_list`` distinguishes embeddings (``object == "list"``) from chat
    responses so a hit from the other endpoint is never served. Streaming
    traces stored as ``{"raw": ...}`` are also rejected.
    """
    if cached is None or not cached.response_json:
        return None
    try:
        cached_payload = json.loads(cached.response_json)
    except json.JSONDecodeError:
        return None
    if not isinstance(cached_payload, dict) or "raw" in cached_payload:
        return None
    if (cached_payload.get("object") == "list") != want_list:
        return None
    await record_cache_hit(
        provider=provider,
        model=model,
        cache_type=cache_type,
        cached_trace_id=cached.id,
        request_payload=trace_payload,
    )
    extra = {"x-idempotency": "cached"} if cache_type == "idempotency" else {"x-cache": "hit"}
    return JSONResponse(
        content=cached_payload,
        status_code=cached.status_code or 200,
        headers={"x-request-id": cached.request_id, **extra},
    )


def _idempotency_payload_mismatch(cached: Any, *, provider: str, model: str, request_payload: dict) -> bool:
    """True if *cached* was stored for the same Idempotency-Key but a different payload.

    Compares the payload fingerprint stored on the trace against the current
    request's. Traces recorded before fingerprints existed (``cache_key`` is
    None) can't be checked and are treated as matching.
    """
    stored_key = getattr(cached, "cache_key", None)
    if stored_key is None:
        return False
    return stored_key != _build_cache_key(provider=provider, model=model, request_payload=request_payload)


def _is_cache_enabled(value: Any) -> bool:
    if value is None:
        return True
    if isinstance(value, bool):
        return value
    if isinstance(value, str):
        lowered = value.strip().lower()
        if lowered in {"1", "true", "yes", "on"}:
            return True
        if lowered in {"0", "false", "no", "off"}:
            return False
    if isinstance(value, int) and value in {0, 1}:
        return bool(value)
    raise ValueError("Invalid 'cache' value. Expected boolean true/false (also accepts 1/0 or true/false strings).")


def _openai_prompt_cache_mode() -> str | None:
    mode = getenv("OPENAI_PROMPT_CACHE_MODE", "").strip().lower()
    return mode if mode in OPENAI_PROMPT_CACHE_MODES else None


def _supports_prompt_cache_options(model: str) -> bool:
    """True for GPT-5.6 and later, the models that accept ``prompt_cache_options``."""
    match = _GPT_VERSION_RE.match(model)
    return match is not None and (int(match.group(1)), int(match.group(2) or 0)) >= (5, 6)


def _inject_openai_prompt_cache_mode(payload: dict, model: str) -> dict:
    """Add ``OPENAI_PROMPT_CACHE_MODE`` as ``prompt_cache_options.mode`` where the model takes it and the client set none."""
    mode = _openai_prompt_cache_mode()
    if mode is None or "prompt_cache_options" in payload or not _supports_prompt_cache_options(model):
        return payload
    return {**payload, "prompt_cache_options": {"mode": mode}}


def log_openai_prompt_cache_mode() -> None:
    raw = getenv("OPENAI_PROMPT_CACHE_MODE", "").strip()
    if not raw:
        return
    if _openai_prompt_cache_mode() is None:
        LOGGER.warning("OPENAI_PROMPT_CACHE_MODE=%r ignored: expected one of %s", raw, ", ".join(sorted(OPENAI_PROMPT_CACHE_MODES)))
    else:
        LOGGER.info("OpenAI prompt cache mode: %s (GPT-5.6+ chat requests that don't set prompt_cache_options)", raw.lower())


def _rate_limiter_for(provider: str) -> RateLimiter | None:
    """Return the client-side rate limiter for *provider*, if it has one."""
    if provider == "openai":
        return openai_rate_limiter
    if provider == "cerebras":
        return cerebras_rate_limiter
    return None


async def _send_upstream_with_retry(
    *,
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    params: dict[str, str],
    payload: dict,
    provider: str,
    upstream_model: str,
    stream: bool,
    est_tokens: int,
) -> tuple[httpx.Response | None, Exception | None, str | None, list | None]:
    """POST to upstream with retry on retryable statuses and connection errors.

    Each attempt acquires its own rate-limit slot (for providers with a
    limiter) so retries are counted. Timeouts are not retried. On a 429 the
    model is blocked in the limiter so queued requests wait (backpressure).

    Returns ``(response, exception, last_retry_after, rate_limit_slot)``;
    exactly one of ``response``/``exception`` is non-None.
    """
    limiter = _rate_limiter_for(provider)
    response: httpx.Response | None = None
    last_exc: Exception | None = None
    last_retry_after: str | None = None
    slot: list | None = None
    for attempt in range(MAX_RETRIES + 1):
        if limiter is not None:
            slot = await limiter.acquire(upstream_model, est_tokens)
        try:
            if stream:
                request_obj = client.build_request("POST", url, headers=headers, params=params, json=payload)
                response = await client.send(request_obj, stream=True)
            else:
                response = await client.post(url, headers=headers, params=params, json=payload)
            last_exc = None
        except httpx.TimeoutException as exception:
            last_exc = exception
            break
        except httpx.HTTPError as exception:
            last_exc = exception
            if attempt < MAX_RETRIES:
                delay = compute_delay(attempt, None)
                LOGGER.warning(
                    "Retry %d/%d for %s/%s after %.1fs (error=%s)",
                    attempt + 1,
                    MAX_RETRIES,
                    provider,
                    upstream_model,
                    delay,
                    exception,
                )
                await asyncio.sleep(delay)
                continue
            break

        last_retry_after = response.headers.get("retry-after")
        if response.status_code in RETRYABLE_STATUSES and attempt < MAX_RETRIES:
            delay = compute_delay(attempt, last_retry_after)
            # Backpressure: block the rate limiter so queued requests wait.
            if response.status_code == 429 and limiter is not None:
                limiter.block_model(upstream_model, parse_retry_after(last_retry_after) or delay)
            LOGGER.warning(
                "Retry %d/%d for %s/%s after %.1fs (status=%d)",
                attempt + 1,
                MAX_RETRIES,
                provider,
                upstream_model,
                delay,
                response.status_code,
            )
            if stream:
                await response.aclose()
            await asyncio.sleep(delay)
            continue
        break
    return response, last_exc, last_retry_after, slot


async def _proxy_http_request(
    *,
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    params: dict[str, str],
    payload: dict,
    provider: str,
    upstream_model: str,
    request_id: str,
    started: float,
    idempotency_key: str | None,
    est_tokens: int = 0,
) -> JSONResponse:
    """Non-streaming HTTP POST with retry, response parsing, and trace recording."""
    response, last_exc, last_retry_after, slot = await _send_upstream_with_retry(
        client=client,
        url=url,
        headers=headers,
        params=params,
        payload=payload,
        provider=provider,
        upstream_model=upstream_model,
        stream=False,
        est_tokens=est_tokens,
    )

    if last_exc is not None:
        timed_out = isinstance(last_exc, httpx.TimeoutException)
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_504_GATEWAY_TIMEOUT if timed_out else status.HTTP_502_BAD_GATEWAY,
            message="Upstream request timed out" if timed_out else "Upstream request failed",
            error=str(last_exc),
            record_status=None,
        )

    latency_ms = round((time.perf_counter() - started) * 1000)

    response_payload: Any
    content_type = response.headers.get("content-type", "")
    if "application/json" in content_type.lower():
        try:
            response_payload = response.json()
        except json.JSONDecodeError:
            response_payload = {"raw": response.text}
    else:
        response_payload = {"raw": response.text}

    usage = response_payload.get("usage") if isinstance(response_payload, dict) else None
    if not isinstance(usage, dict):
        usage = {}
    if slot is not None:
        limiter = _rate_limiter_for(provider)
        if limiter is not None:
            limiter.record(slot, usage.get("prompt_tokens", 0))

    # The stats read prompt_tokens/completion_tokens from the stored usage and
    # fall back to these columns: a decision model reports input/output_tokens.
    token_counts = {}
    if "prompt_tokens" not in usage:
        token_counts = {"tok_in": usage.get("input_tokens"), "tok_out": usage.get("output_tokens")}

    await record_trace(
        request_id=request_id,
        provider=provider,
        model=upstream_model,
        status_code=response.status_code,
        latency_ms=latency_ms,
        request_payload=payload,
        response_payload=response_payload,
        idempotency_key=idempotency_key,
        **token_counts,
    )

    resp_headers = _filter_response_headers(response.headers, include_content_encoding=False)
    resp_headers["x-request-id"] = request_id
    # Forward Retry-After on final failure with retryable status.
    if response.status_code in RETRYABLE_STATUSES and last_retry_after:
        resp_headers["retry-after"] = last_retry_after
    return JSONResponse(
        content=response_payload,
        status_code=response.status_code,
        headers=resp_headers,
    )


async def _gemini_call_with_retry(upstream_model: str, call) -> tuple[Any, list | None, Exception | None]:
    """Run *call* (an async factory) with retries, honouring Gemini retry hints.

    Each attempt acquires its own rate-limit slot so retries are counted;
    failed attempts have their slot recorded at 0 tokens.

    Returns ``(result, slot, exception)``; ``exception`` is None on success.
    """
    last_exc: Exception | None = None
    slot: list | None = None
    result: Any = None
    for attempt in range(MAX_RETRIES + 1):
        slot = await gemini_rate_limiter.acquire(upstream_model)
        try:
            result = await call()
            last_exc = None
            break
        except Exception as exception:  # noqa: BLE001
            last_exc = exception
            gemini_rate_limiter.record(slot, 0)
            if attempt < MAX_RETRIES:
                delay = compute_delay(attempt, None)
                retry_after = parse_gemini_retry_after(exception)
                if retry_after is not None:
                    delay = max(delay, retry_after)
                LOGGER.warning(
                    "Retry %d/%d for gemini/%s after %.1fs (error=%s)",
                    attempt + 1,
                    MAX_RETRIES,
                    upstream_model,
                    delay,
                    exception,
                )
                await asyncio.sleep(delay)
    return result, slot, last_exc


async def _handle_gemini_request(
    *,
    request_id: str,
    started: float,
    incoming_payload: dict[str, Any],
    trace_payload: dict[str, Any],
    upstream_model: str,
    api_key: str,
    stream: bool,
    idempotency_key: str | None = None,
) -> JSONResponse | StreamingResponse:
    system_instruction, contents = build_gemini_contents(incoming_payload.get("messages", []))
    if not contents:
        return await _trace_error_response(
            request_id=request_id,
            provider="gemini",
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_400_BAD_REQUEST,
            message="Gemini requests must include at least one non-system message.",
        )

    gemini_config = build_gemini_config(incoming_payload, system_instruction)
    created = int(time.time())

    if stream:
        slot = await gemini_rate_limiter.acquire(upstream_model)

        # No retry for Gemini streaming — can't distinguish initial vs mid-stream errors.
        async def stream_body():
            chunks: list[str] = []
            usage_metadata: Any | None = None
            sent_role = False
            try:
                async for chunk in stream_gemini_response(
                    api_key=api_key,
                    model=upstream_model,
                    contents=contents,
                    config=gemini_config,
                ):
                    text = getattr(chunk, "text", None)
                    if text:
                        delta: dict[str, Any]
                        if not sent_role:
                            delta = {"role": "assistant", "content": text}
                            sent_role = True
                        else:
                            delta = {"content": text}
                        chunks.append(text)
                        yield build_openai_stream_chunk(
                            request_id=request_id,
                            model=upstream_model,
                            delta=delta,
                            finish_reason=None,
                            created=created,
                        )
                    usage_metadata = getattr(chunk, "usage_metadata", None) or usage_metadata
            except Exception as exception:  # noqa: BLE001
                gemini_rate_limiter.record(slot, 0)
                await record_trace(
                    request_id=request_id,
                    provider="gemini",
                    model=upstream_model,
                    status_code=None,
                    latency_ms=round((time.perf_counter() - started) * 1000),
                    request_payload=trace_payload,
                    response_payload=None,
                    error=str(exception),
                    idempotency_key=idempotency_key,
                )
                raise

            full_text = "".join(chunks)
            usage = usage_to_openai(usage_metadata)
            gemini_rate_limiter.record(slot, (usage or {}).get("prompt_tokens", 0))
            response_payload = build_openai_response(
                request_id=request_id,
                model=upstream_model,
                text=full_text,
                usage=usage,
                created=created,
            )
            await record_trace(
                request_id=request_id,
                provider="gemini",
                model=upstream_model,
                status_code=status.HTTP_200_OK,
                latency_ms=round((time.perf_counter() - started) * 1000),
                request_payload=trace_payload,
                response_payload=response_payload,
                idempotency_key=idempotency_key,
            )

            yield build_openai_stream_chunk(
                request_id=request_id,
                model=upstream_model,
                delta={},
                finish_reason="stop",
                created=created,
            )
            yield build_openai_done_chunk()

        return StreamingResponse(
            stream_body(),
            status_code=status.HTTP_200_OK,
            media_type="text/event-stream",
            headers={"x-request-id": request_id},
        )

    # Non-streaming Gemini: retry on exceptions.
    response, slot, last_exc = await _gemini_call_with_retry(
        upstream_model,
        lambda: generate_gemini_response(
            api_key=api_key,
            model=upstream_model,
            contents=contents,
            config=gemini_config,
        ),
    )
    if last_exc is not None:
        return await _trace_error_response(
            request_id=request_id,
            provider="gemini",
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_502_BAD_GATEWAY,
            message="Gemini request failed",
            error=str(last_exc),
            record_status=None,
        )

    text = getattr(response, "text", "")
    usage = usage_to_openai(getattr(response, "usage_metadata", None))
    if slot is not None:
        gemini_rate_limiter.record(slot, (usage or {}).get("prompt_tokens", 0))
    response_payload = build_openai_response(
        request_id=request_id,
        model=upstream_model,
        text=text or "",
        usage=usage,
        created=created,
    )
    await record_trace(
        request_id=request_id,
        provider="gemini",
        model=upstream_model,
        status_code=status.HTTP_200_OK,
        latency_ms=round((time.perf_counter() - started) * 1000),
        request_payload=trace_payload,
        response_payload=response_payload,
        idempotency_key=idempotency_key,
    )
    return JSONResponse(
        content=response_payload,
        status_code=status.HTTP_200_OK,
        headers={"x-request-id": request_id},
    )


async def _stream_chat_request(
    *,
    client: httpx.AsyncClient,
    url: str,
    headers: dict[str, str],
    params: dict[str, str],
    outgoing_payload: dict,
    provider: str,
    upstream_model: str,
    request_id: str,
    started: float,
    idempotency_key: str | None,
) -> JSONResponse | StreamingResponse:
    """Streaming chat: retry before the stream begins, then proxy raw SSE.

    Data lines are parsed incrementally as they pass through so a structured
    ``chat.completion`` trace (text + usage) can be recorded afterwards.
    """
    # Ask upstream to include usage stats in the final streaming chunk.
    outgoing_payload = {
        **outgoing_payload,
        "stream_options": {"include_usage": True},
    }
    response, last_exc, _last_retry_after, slot = await _send_upstream_with_retry(
        client=client,
        url=url,
        headers=headers,
        params=params,
        payload=outgoing_payload,
        provider=provider,
        upstream_model=upstream_model,
        stream=True,
        est_tokens=estimate_tokens(outgoing_payload),
    )

    if last_exc is not None:
        timed_out = isinstance(last_exc, httpx.TimeoutException)
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=outgoing_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_504_GATEWAY_TIMEOUT if timed_out else status.HTTP_502_BAD_GATEWAY,
            message="Upstream request timed out" if timed_out else "Upstream request failed",
            error="Upstream request timed out" if timed_out else str(last_exc),
            record_status=None,
        )

    async def stream_body():
        text_parts: list[str] = []
        usage: dict | None = None
        created: int | None = None
        buf = ""
        decoder = codecs.getincrementaldecoder("utf-8")(errors="replace")

        def ingest(line: str) -> None:
            nonlocal usage, created
            line = line.strip()
            if not line.startswith("data: ") or line == "data: [DONE]":
                return
            try:
                parsed = json.loads(line[6:])
            except json.JSONDecodeError:
                return
            if created is None:
                created = parsed.get("created")
            for choice in parsed.get("choices") or []:
                content = (choice.get("delta") or {}).get("content")
                if content:
                    text_parts.append(content)
            if parsed.get("usage"):
                usage = parsed["usage"]

        try:
            async for raw_chunk in response.aiter_raw():
                yield raw_chunk
                buf += decoder.decode(raw_chunk)
                # Process complete SSE lines from the buffer.
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    ingest(line)
            # Flush decoder and process any remaining data in the buffer.
            buf += decoder.decode(b"", final=True)
            ingest(buf)
        finally:
            try:
                await response.aclose()
            except Exception:  # noqa: BLE001
                LOGGER.warning("Failed to close upstream response for %s", request_id)
            reconstructed = build_openai_response(
                request_id=request_id,
                model=upstream_model,
                text="".join(text_parts),
                usage=usage,
                created=created,
            )
            limiter = _rate_limiter_for(provider)
            if slot is not None and limiter is not None:
                limiter.record(slot, (usage or {}).get("prompt_tokens", 0))
            await record_trace(
                request_id=request_id,
                provider=provider,
                model=upstream_model,
                status_code=response.status_code,
                latency_ms=round((time.perf_counter() - started) * 1000),
                request_payload=outgoing_payload,
                response_payload=reconstructed,
                idempotency_key=idempotency_key,
            )

    filtered_headers = _filter_response_headers(response.headers)
    filtered_headers["x-request-id"] = request_id
    return StreamingResponse(
        stream_body(),
        status_code=response.status_code,
        media_type=response.headers.get("content-type"),
        headers=filtered_headers,
    )


@app.post("/v1/chat/completions")
async def chat_completions(request: Request, payload: ChatCompletionRequest):
    request_id = str(uuid.uuid4())
    started = time.perf_counter()
    idempotency_key = request.headers.get("idempotency-key")
    if idempotency_key and len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LEN:
        return error_response(
            status.HTTP_400_BAD_REQUEST,
            f"Idempotency-Key exceeds maximum length of {MAX_IDEMPOTENCY_KEY_LEN}",
            request_id,
        )
    incoming_payload = payload.model_dump(exclude_unset=True)
    provider, upstream_model = parse_model(payload.model)
    stream = bool(payload.stream)

    cache_value = incoming_payload.get("cache", True)
    try:
        cache_enabled = _is_cache_enabled(cache_value)
    except ValueError as exception:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload={**incoming_payload, "model": upstream_model, "stream": stream},
            idempotency_key=idempotency_key,
            http_status=status.HTTP_400_BAD_REQUEST,
            message=str(exception),
        )

    incoming_payload.pop("cache", None)
    trace_payload = {**incoming_payload, "model": upstream_model, "stream": stream}

    # The OpenAI prompt-cache mode is injected before the cache and idempotency
    # lookups: traces record the payload as sent upstream, so lookup hashes must
    # be computed from the same (injected) payload. (Anthropic requests go
    # through Claude Code, which manages its own prompt caching.)
    if provider == "openai":
        outgoing_payload = _inject_openai_prompt_cache_mode(trace_payload, upstream_model)
    else:
        outgoing_payload = trace_payload

    # --- Idempotency check (non-streaming only) ---
    if idempotency_key and not stream:
        cached = await lookup_idempotency(idempotency_key, provider=provider, model=upstream_model)
        if cached is not None and _idempotency_payload_mismatch(cached, provider=provider, model=upstream_model, request_payload=outgoing_payload):
            return await _trace_error_response(
                request_id=request_id,
                provider=provider,
                model=upstream_model,
                started=started,
                trace_payload=trace_payload,
                idempotency_key=idempotency_key,
                http_status=status.HTTP_409_CONFLICT,
                message=f"Idempotency-Key {idempotency_key!r} was already used with a different request payload",
            )
        served = await _serve_cached_response(
            cached,
            provider=provider,
            model=upstream_model,
            cache_type="idempotency",
            want_list=False,
            trace_payload=trace_payload,
        )
        if served is not None:
            return served

    if provider not in PROVIDERS:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_400_BAD_REQUEST,
            message=f"Unknown provider: {provider}",
        )

    # --- Response cache (non-streaming only) ---
    if cache_enabled and not stream:
        cached = await lookup_response_cache(
            provider=provider,
            model=upstream_model,
            request_payload=outgoing_payload,
        )
        served = await _serve_cached_response(
            cached,
            provider=provider,
            model=upstream_model,
            cache_type="response",
            want_list=False,
            trace_payload=trace_payload,
        )
        if served is not None:
            return served

    config_error = await _provider_config_error(provider)
    if config_error:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_503_SERVICE_UNAVAILABLE,
            message=f"Provider {provider!r} is not configured",
            error=config_error,
        )

    if provider == claude_code.PROVIDER:
        return await claude_code.handle_chat(
            request_id=request_id,
            started=started,
            incoming_payload=incoming_payload,
            trace_payload=trace_payload,
            upstream_model=upstream_model,
            stream=stream,
            idempotency_key=idempotency_key,
        )

    config = get_provider_config(provider)
    if not config.allows(upstream_model):
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_404_NOT_FOUND,
            message=f"Model {upstream_model!r} is not in {provider.upper()}_MODELS",
        )

    if provider == "gemini":
        return await _handle_gemini_request(
            request_id=request_id,
            started=started,
            incoming_payload=incoming_payload,
            trace_payload=trace_payload,
            upstream_model=upstream_model,
            api_key=config.api_key,
            stream=stream,
            idempotency_key=idempotency_key,
        )

    headers = {"Content-Type": "application/json"}
    auth_headers, auth_params = build_auth(config)
    headers.update(auth_headers)

    url = build_chat_url(config.base_url)

    client: httpx.AsyncClient = request.app.state.http_client

    if stream:
        return await _stream_chat_request(
            client=client,
            url=url,
            headers=headers,
            params=auth_params,
            outgoing_payload=outgoing_payload,
            provider=provider,
            upstream_model=upstream_model,
            request_id=request_id,
            started=started,
            idempotency_key=idempotency_key,
        )

    return await _proxy_http_request(
        client=client,
        url=url,
        headers=headers,
        params=auth_params,
        payload=outgoing_payload,
        provider=provider,
        upstream_model=upstream_model,
        request_id=request_id,
        started=started,
        idempotency_key=idempotency_key,
        est_tokens=estimate_tokens(outgoing_payload),
    )


@app.post("/v1/embeddings")
async def embeddings(request: Request, payload: EmbeddingRequest):
    request_id = str(uuid.uuid4())
    started = time.perf_counter()
    idempotency_key = request.headers.get("idempotency-key")
    if idempotency_key and len(idempotency_key) > MAX_IDEMPOTENCY_KEY_LEN:
        return error_response(
            status.HTTP_400_BAD_REQUEST,
            f"Idempotency-Key exceeds maximum length of {MAX_IDEMPOTENCY_KEY_LEN}",
            request_id,
        )
    incoming_payload = payload.model_dump(exclude_unset=True)
    provider, upstream_model = parse_model(payload.model)

    cache_value = incoming_payload.get("cache", True)
    try:
        cache_enabled = _is_cache_enabled(cache_value)
    except ValueError as exception:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload={**incoming_payload, "model": upstream_model},
            idempotency_key=idempotency_key,
            http_status=status.HTTP_400_BAD_REQUEST,
            message=str(exception),
        )

    incoming_payload.pop("cache", None)
    trace_payload = {**incoming_payload, "model": upstream_model}

    # --- Idempotency check ---
    if idempotency_key:
        cached = await lookup_idempotency(idempotency_key, provider=provider, model=upstream_model)
        if cached is not None and _idempotency_payload_mismatch(cached, provider=provider, model=upstream_model, request_payload=trace_payload):
            return await _trace_error_response(
                request_id=request_id,
                provider=provider,
                model=upstream_model,
                started=started,
                trace_payload=trace_payload,
                idempotency_key=idempotency_key,
                http_status=status.HTTP_409_CONFLICT,
                message=f"Idempotency-Key {idempotency_key!r} was already used with a different request payload",
            )
        served = await _serve_cached_response(
            cached,
            provider=provider,
            model=upstream_model,
            cache_type="idempotency",
            want_list=True,
            trace_payload=trace_payload,
        )
        if served is not None:
            return served

    if provider not in PROVIDERS:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_400_BAD_REQUEST,
            message=f"Unknown provider: {provider}",
        )

    if provider == claude_code.PROVIDER:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_400_BAD_REQUEST,
            message="anthropic has no embeddings endpoint",
        )

    # --- Response cache ---
    if cache_enabled:
        cached = await lookup_response_cache(
            provider=provider,
            model=upstream_model,
            request_payload=trace_payload,
        )
        served = await _serve_cached_response(
            cached,
            provider=provider,
            model=upstream_model,
            cache_type="response",
            want_list=True,
            trace_payload=trace_payload,
        )
        if served is not None:
            return served

    config_error = await _provider_config_error(provider)
    if config_error:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_503_SERVICE_UNAVAILABLE,
            message=f"Provider {provider!r} is not configured",
            error=config_error,
        )
    config = get_provider_config(provider)
    if not config.allows(upstream_model):
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_404_NOT_FOUND,
            message=f"Model {upstream_model!r} is not in {provider.upper()}_MODELS",
        )

    # Normalize input to list of strings.
    raw_input = payload.input
    input_texts = [raw_input] if isinstance(raw_input, str) else list(raw_input)

    if not input_texts:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=idempotency_key,
            http_status=status.HTTP_400_BAD_REQUEST,
            message="input must not be empty",
        )

    # --- Gemini embedding via SDK ---
    if provider == "gemini":
        emb_vectors, slot, last_exc = await _gemini_call_with_retry(
            upstream_model,
            lambda: generate_gemini_embedding(
                api_key=config.api_key,
                model=upstream_model,
                texts=input_texts,
            ),
        )
        if last_exc is not None:
            return await _trace_error_response(
                request_id=request_id,
                provider="gemini",
                model=upstream_model,
                started=started,
                trace_payload=trace_payload,
                idempotency_key=idempotency_key,
                http_status=status.HTTP_502_BAD_GATEWAY,
                message="Gemini embedding request failed",
                error=str(last_exc),
                record_status=None,
            )

        response_payload = build_openai_embedding_response(
            model=upstream_model,
            embeddings=emb_vectors,
            input_texts=input_texts,
        )
        if slot is not None:
            gemini_rate_limiter.record(slot, response_payload.get("usage", {}).get("prompt_tokens", 0))
        await record_trace(
            request_id=request_id,
            provider="gemini",
            model=upstream_model,
            status_code=status.HTTP_200_OK,
            latency_ms=round((time.perf_counter() - started) * 1000),
            request_payload=trace_payload,
            response_payload=response_payload,
            idempotency_key=idempotency_key,
        )
        return JSONResponse(
            content=response_payload,
            status_code=status.HTTP_200_OK,
            headers={"x-request-id": request_id},
        )

    # --- HTTP provider embedding ---
    http_headers = {"Content-Type": "application/json"}
    auth_headers, auth_params = build_auth(config)
    http_headers.update(auth_headers)
    url = build_embeddings_url(config.base_url)
    client: httpx.AsyncClient = request.app.state.http_client

    return await _proxy_http_request(
        client=client,
        url=url,
        headers=http_headers,
        params=auth_params,
        payload=trace_payload,
        provider=provider,
        upstream_model=upstream_model,
        request_id=request_id,
        started=started,
        idempotency_key=idempotency_key,
    )


@app.post("/v1/systemone")
async def systemone(request: Request, payload: SystemOneRequest):
    """Typed questions about a document, answered by a decision model on the local server.

    It returns probabilities for the given options instead of text, so there is
    nothing to stream. The same request always gets the same answer, so the
    response cache covers retries and Idempotency-Key is not used.
    """
    request_id = str(uuid.uuid4())
    started = time.perf_counter()
    trace_payload = payload.model_dump(exclude_unset=True)
    cache_value = trace_payload.pop("cache", True)
    provider, upstream_model = parse_model(payload.model)
    trace_payload["model"] = upstream_model

    async def fail(http_status: int, message: str, error: str | None = None) -> JSONResponse:
        return await _trace_error_response(
            request_id=request_id,
            provider=provider,
            model=upstream_model,
            started=started,
            trace_payload=trace_payload,
            idempotency_key=None,
            http_status=http_status,
            message=message,
            error=error,
        )

    try:
        cache_enabled = _is_cache_enabled(cache_value)
    except ValueError as exception:
        return await fail(status.HTTP_400_BAD_REQUEST, str(exception))

    if provider != LOCAL:
        return await fail(status.HTTP_400_BAD_REQUEST, f"/v1/systemone only serves {LOCAL}/ models, not {provider}/{upstream_model}")
    config_error = await _provider_config_error(provider)
    if config_error:
        return await fail(status.HTTP_503_SERVICE_UNAVAILABLE, f"Provider {provider!r} is not configured", config_error)
    config = get_provider_config(provider)
    if not config.allows(upstream_model):
        return await fail(status.HTTP_404_NOT_FOUND, f"Model {upstream_model!r} is not in {provider.upper()}_MODELS")

    if cache_enabled:
        served = await _serve_cached_response(
            await lookup_response_cache(provider=provider, model=upstream_model, request_payload=trace_payload),
            provider=provider,
            model=upstream_model,
            cache_type="response",
            want_list=False,
            trace_payload=trace_payload,
        )
        if served is not None:
            return served

    auth_headers, auth_params = build_auth(config)
    return await _proxy_http_request(
        client=request.app.state.http_client,
        url=build_systemone_url(config.base_url),
        headers={"Content-Type": "application/json", **auth_headers},
        params=auth_params,
        payload=trace_payload,
        provider=provider,
        upstream_model=upstream_model,
        request_id=request_id,
        started=started,
        idempotency_key=None,
    )
