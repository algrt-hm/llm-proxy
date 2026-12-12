"""Brave Search API pass-through.

Brave is not an LLM provider, so it stays out of PROVIDERS (model parsing,
key validation and model listing would all misfire on it). Instead it gets its
own route that mirrors Brave's URL layout under ``/brave/res/v1``: a client
points its Brave base URL at ``http://<proxy>/brave/res/v1`` and keeps every
path and query parameter unchanged, while the proxy holds ``BRAVE_API_KEY`` and
records each call as a trace (provider ``brave``, model = the endpoint path).

A second key, ``BRAVE_API_KEY_2``, is a fallback: when Brave refuses the
first key (401/402/403, or 429 once its quota is spent) the same request is sent
again with the second. The first key is preferred: a refused key is skipped for
``BRAVE_KEY_COOLDOWN_S`` seconds rather than sent every search, then tried again.

Search results are never served from the response cache: the cache has no TTL,
and a web search is exactly the request whose answer should change over time.
"""

import asyncio
import json
import logging
import re
import time
import uuid
from os import getenv

import httpx
from fastapi import APIRouter, Request, status
from fastapi.responses import Response

from .constants import PACKAGE_NAME
from .errors import error_response
from .retry import MAX_RETRIES, RETRYABLE_STATUSES, compute_delay, parse_retry_after
from .tokens import count_payload_tokens_async
from .tracing import record_trace

LOGGER = logging.getLogger(PACKAGE_NAME)

PROVIDER = "brave"
DEFAULT_BASE_URL = "https://api.search.brave.com/res/v1"
# Brave's endpoints are short lowercase paths (web/search, llm/context,
# summarizer/search, ...). Anything else, including "..", is refused rather
# than forwarded with the proxy's key attached.
PATH_RE = re.compile(r"^[a-z0-9_-]+(/[a-z0-9_-]+)*$")
# traces.model is VARCHAR(256); no real Brave endpoint is anywhere near this.
MAX_PATH_LEN = 128
# traces.model for refused paths, so client-chosen strings never reach that
# column (the raw path stays in the request payload).
INVALID_PATH_MODEL = "invalid-path"
# Request headers worth forwarding: content negotiation, API versioning, cache
# control and Brave's location hints. The client's own auth header is never
# forwarded; the proxy supplies the key.
FORWARDED_HEADERS = {"accept", "api-version", "cache-control", "content-type", "user-agent"}
FORWARDED_HEADER_PREFIX = "x-loc-"
# The shared client's timeout is sized for LLM generations (900s); a search
# that has not answered within seconds is not going to.
TIMEOUT_S = float(getenv("BRAVE_TIMEOUT_S", "30"))
# Brave meters per second (1 rps on the free plan). 0 disables pacing. Limits
# are per subscription and shared by every key on it (Brave's rate-limiting
# guide), so one pacer for both keys is exact when they are on one subscription
# and merely cautious when they are not: with failover, nearly all traffic goes
# through one key at a time anyway. Set it to the slower plan's rate.
RPS = float(getenv("BRAVE_RPS", "1"))
# Subscription keys in the order they are tried.
KEY_VARS = ("BRAVE_API_KEY", "BRAVE_API_KEY_2")
# Statuses that say "not with this key" (bad or revoked key, plan or credits
# exhausted, quota spent) rather than "not right now", so the next key is tried
# straight away instead of retrying the same one.
KEY_FAILOVER_STATUSES = {401, 402, 403, 429}
# How long a refused key is skipped before it is tried again. A dead key would
# otherwise cost every search a wasted round trip (and a warning) for as long as
# it stays dead; a key that comes back (credits added, the month's quota reset)
# is noticed within this time. 0 disables the skip.
KEY_COOLDOWN_S = float(getenv("BRAVE_KEY_COOLDOWN_S", "300"))

router = APIRouter()


class Pacer:
    """Spaces upstream calls at least ``1/rps`` apart.

    Brave's quota is a per-second window, which the 60s sliding window in
    ``ratelimit.RateLimiter`` cannot express: a burst of five inside one second
    is within any per-minute budget and still draws four 429s.
    """

    def __init__(self, rps: float) -> None:
        self._interval = 1.0 / rps if rps > 0 else 0.0
        self._next_at = 0.0

    async def acquire(self) -> None:
        # No lock: the slot is read and reserved without an await in between.
        now = time.monotonic()
        wait = self._next_at - now
        self._next_at = max(now, self._next_at) + self._interval
        if wait > 0:
            await asyncio.sleep(wait)

    def block(self, seconds: float) -> None:
        """Backpressure after an upstream 429: send nothing new for *seconds*."""
        self._next_at = max(self._next_at, time.monotonic() + seconds)


pacer = Pacer(RPS)


class KeyCooldown:
    """Remembers which keys Brave has refused, and until when.

    A refused key is skipped rather than sent every search, then tried again
    once its cooldown has passed. ``clock`` is injectable for tests.
    """

    def __init__(self, clock=time.monotonic) -> None:
        self._clock = clock
        self._until: dict[int, float] = {}

    def refuse(self, slot: int, seconds: float) -> None:
        self._until[slot] = max(self._until.get(slot, 0.0), self._clock() + seconds)

    def is_refused(self, slot: int) -> bool:
        return self._until.get(slot, 0.0) > self._clock()

    def refused(self) -> list[int]:
        now = self._clock()
        return sorted(slot for slot, until in self._until.items() if until > now)


key_cooldown = KeyCooldown()


def brave_api_keys() -> list[tuple[int, str]]:
    """The configured keys as ``(slot, key)``, slot indexing KEY_VARS."""
    keys = []
    for slot, var in enumerate(KEY_VARS):
        key = (getenv(var) or "").strip()
        if key:
            keys.append((slot, key))
    return keys


def brave_status() -> dict[str, object]:
    """The ``brave`` entry of ``GET /status``: how many keys, and which are cooling down."""
    keys = brave_api_keys()
    return {
        "configured": bool(keys),
        "keys": len(keys),
        "cooldown": [KEY_VARS[slot] for slot in key_cooldown.refused()],
    }


def brave_base_url() -> str:
    return (getenv("BRAVE_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")


def _forwarded_headers(request: Request) -> dict[bytes, bytes]:
    # Bytes, not str: Starlette decodes header values as latin-1 and httpx
    # encodes str values as ASCII, so "X-Loc-City: São Paulo" would raise.
    # Lowercase keys so the client's Accept replaces the default.
    headers = {b"accept": b"application/json"}
    for name, value in request.headers.items():
        lowered = name.lower()
        if lowered in FORWARDED_HEADERS or lowered.startswith(FORWARDED_HEADER_PREFIX):
            headers[lowered.encode("latin-1")] = value.encode("latin-1")
    return headers


def _retry_after(response: httpx.Response) -> str | None:
    """Retry-After, else the per-second window of X-RateLimit-Reset ("1, 1419704")."""
    reset = response.headers.get("x-ratelimit-reset", "").split(",")[0].strip()
    return response.headers.get("retry-after") or reset or None


def _window_pair(value: str) -> tuple[int, int] | None:
    """A Brave rate-limit header's two values: the per-second window, then the month's."""
    parts = [part.strip() for part in value.split(",")]
    if len(parts) != 2 or not all(part.isdigit() for part in parts):
        return None
    return int(parts[0]), int(parts[1])


def _cooldown_for(response: httpx.Response) -> float:
    """How long to skip the key this response refused.

    A 429 for the per-second window alone clears when the window does, so the
    key is back for the next search. A 429 with the month's quota spent, a 429
    that says nothing about which window, or a 401/402/403 lasts KEY_COOLDOWN_S.
    """
    if KEY_COOLDOWN_S <= 0:
        return 0.0
    if response.status_code != status.HTTP_429_TOO_MANY_REQUESTS:
        return KEY_COOLDOWN_S
    limit = _window_pair(response.headers.get("x-ratelimit-limit", ""))
    remaining = _window_pair(response.headers.get("x-ratelimit-remaining", ""))
    if limit is None or remaining is None:
        return KEY_COOLDOWN_S
    # A plan with no monthly quota reports a monthly limit of 0, not an exhausted one.
    if limit[1] > 0 and remaining[1] <= 0:
        return KEY_COOLDOWN_S
    return min(parse_retry_after(_retry_after(response)) or 1.0, KEY_COOLDOWN_S)


@router.api_route("/brave/res/v1/{path:path}", methods=["GET", "POST"])
async def brave_proxy(path: str, request: Request) -> Response:
    request_id = str(uuid.uuid4())
    started = time.perf_counter()
    # Query params as a list of pairs: Brave accepts repeated keys (goggles).
    params = [(k, v) for k, v in request.query_params.multi_items() if k.lower() != "x-subscription-token"]
    trace_payload: dict[str, object] = {"path": path, "params": params}
    body: bytes | None = None
    if request.method == "POST":
        body = await request.body()
        trace_payload["method"] = "POST"
        try:
            trace_payload["body"] = json.loads(body)
        except ValueError:
            trace_payload["body"] = body.decode("utf-8", errors="replace")
    valid_path = len(path) <= MAX_PATH_LEN and PATH_RE.fullmatch(path) is not None

    async def trace(status_code: int | None, response_payload: object | None, error: str | None = None) -> None:
        latency_ms = round((time.perf_counter() - started) * 1000)
        tok_in, tok_out = await count_payload_tokens_async(trace_payload, response_payload)
        await record_trace(
            request_id=request_id,
            provider=PROVIDER,
            model=path if valid_path else INVALID_PATH_MODEL,
            status_code=status_code,
            latency_ms=latency_ms,
            request_payload=trace_payload,
            response_payload=response_payload,
            error=error,
            tok_in=tok_in,
            tok_out=tok_out,
        )

    if not valid_path:
        await trace(status.HTTP_400_BAD_REQUEST, None, f"invalid Brave path {path[:MAX_PATH_LEN]!r}")
        return error_response(status.HTTP_400_BAD_REQUEST, f"Invalid Brave API path: {path[:MAX_PATH_LEN]!r}", request_id)

    keys = brave_api_keys()
    if not keys:
        await trace(status.HTTP_503_SERVICE_UNAVAILABLE, None, "BRAVE_API_KEY is not set")
        return error_response(status.HTTP_503_SERVICE_UNAVAILABLE, "Brave Search is not configured (BRAVE_API_KEY is not set)", request_id)
    # Skip keys Brave refused lately; when every key is cooling down, try them all.
    skipped = [slot for slot, _ in keys if key_cooldown.is_refused(slot)]
    if skipped and len(skipped) < len(keys):
        keys = [(slot, key) for slot, key in keys if slot not in skipped]
        # Which keys were passed over, never the keys themselves.
        trace_payload["skipped"] = [KEY_VARS[slot] for slot in skipped]

    headers = _forwarded_headers(request)
    url = f"{brave_base_url()}/{path}"
    client: httpx.AsyncClient = request.app.state.http_client

    response: httpx.Response | None = None
    key_index = 0
    attempt = 0
    while True:
        slot, api_key = keys[key_index]
        headers[b"x-subscription-token"] = api_key.encode("utf-8")
        if slot > 0:
            # Which key was in use, never the key itself.
            trace_payload["key"] = KEY_VARS[slot]
        # Every attempt takes its own slot, so retries are paced too.
        await pacer.acquire()
        try:
            response = await client.request(request.method, url, params=params, headers=headers, content=body, timeout=TIMEOUT_S)
        except httpx.TimeoutException as exception:
            await trace(None, None, str(exception))
            return error_response(status.HTTP_504_GATEWAY_TIMEOUT, "Upstream request timed out", request_id)
        except httpx.HTTPError as exception:
            if attempt < MAX_RETRIES:
                delay = compute_delay(attempt, None)
                LOGGER.warning("Retry %d/%d for brave/%s after %.1fs (error=%s)", attempt + 1, MAX_RETRIES, path, delay, exception)
                await asyncio.sleep(delay)
                attempt += 1
                continue
            await trace(None, None, str(exception))
            return error_response(status.HTTP_502_BAD_GATEWAY, "Upstream request failed", request_id)

        retry_after = _retry_after(response)
        if response.status_code in KEY_FAILOVER_STATUSES and key_index + 1 < len(keys):
            # No backpressure here: a key whose quota is spent answers 429 on
            # every call, and blocking would slow every search to its reset. A
            # per-second limit the keys share (one subscription) will 429 the
            # next key too, and block there; a second subscription has its own.
            cooldown = _cooldown_for(response)
            key_cooldown.refuse(slot, cooldown)
            next_var = KEY_VARS[keys[key_index + 1][0]]
            LOGGER.warning(
                "brave/%s: %s refused (status=%d), trying %s (%s skipped for %.0fs)",
                path,
                KEY_VARS[slot],
                response.status_code,
                next_var,
                KEY_VARS[slot],
                cooldown,
            )
            key_index += 1
            attempt = 0
            continue
        if response.status_code == status.HTTP_429_TOO_MANY_REQUESTS:
            # Backpressure: hold queued searches until Brave's window resets.
            pacer.block(parse_retry_after(retry_after) or 1.0)
        if response.status_code in RETRYABLE_STATUSES and attempt < MAX_RETRIES:
            delay = compute_delay(attempt, retry_after)
            LOGGER.warning("Retry %d/%d for brave/%s after %.1fs (status=%d)", attempt + 1, MAX_RETRIES, path, delay, response.status_code)
            await asyncio.sleep(delay)
            attempt += 1
            continue
        break

    assert response is not None
    # Parsed only for the trace; the client gets Brave's bytes back untouched.
    try:
        trace_response: object = response.json()
    except ValueError:
        trace_response = {"raw": response.text}

    await trace(response.status_code, trace_response, None if response.is_success else f"Brave returned HTTP {response.status_code}")

    resp_headers = {"x-request-id": request_id}
    # Brave's quota headers are useful to the caller; pass them through.
    for name, value in response.headers.items():
        if name.lower().startswith("x-ratelimit-") or name.lower() == "retry-after":
            resp_headers[name] = value
    return Response(
        content=response.content,
        status_code=response.status_code,
        headers=resp_headers,
        media_type=response.headers.get("content-type"),
    )
