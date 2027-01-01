import asyncio
import json
import logging
import time
from collections import deque

from .constants import PACKAGE_NAME

LOGGER = logging.getLogger(PACKAGE_NAME)


RPM = 22  # ~10% below Gemini free-tier limit (25 RPM)
TPM = 900_000  # ~10% below Gemini free-tier limit (1M TPM)
WINDOW = 60.0

# How often (in seconds) to sweep stale per-model state.
_EVICT_INTERVAL = WINDOW

# OpenAI per-model rate limits (rpm, tpm).
# Models not listed here fall back to the OpenAI defaults.
# The gpt-5.2+ rows were read from the account's own x-ratelimit-limit-* response
# headers on 2026-09-16.  Each `-pro` variant needs its own row: it is metered far
# more tightly than the base model, and longest-prefix matching would otherwise
# hand it the base model's much larger budget.
OPENAI_MODEL_LIMITS: dict[str, tuple[int, int]] = {
    "gpt-5.6-sol": (10_000, 4_000_000),
    "gpt-5.6-luna": (10_000, 10_000_000),
    "gpt-5.6-terra": (10_000, 4_000_000),
    "gpt-5.5": (10_000, 4_000_000),
    "gpt-5.5-pro": (1_000, 1_000_000),
    "gpt-5.4": (10_000, 4_000_000),
    "gpt-5.4-mini": (10_000, 10_000_000),
    "gpt-5.4-nano": (10_000, 10_000_000),
    "gpt-5.4-pro": (1_000, 400_000),
    "gpt-5.2": (10_000, 4_000_000),
    "gpt-5.2-pro": (1_000, 400_000),
    "gpt-5.1": (5_000, 2_000_000),
    "gpt-5-mini": (5_000, 4_000_000),
    "gpt-5-nano": (5_000, 4_000_000),
    "gpt-4.1": (5_000, 800_000),
    "gpt-4.1-mini": (5_000, 4_000_000),
    "gpt-4.1-nano": (5_000, 4_000_000),
    "o3": (5_000, 800_000),
    "o4-mini": (5_000, 4_000_000),
    "gpt-4o": (5_000, 800_000),
    "gpt-4o-realtime-preview": (5_000, 800_000),
    "text-embedding-3-small": (5_000, 5_000_000),
    "text-embedding-3-large": (5_000, 5_000_000),
}


# Cerebras per-model rate limits (rpm, tpm).
# Read from the account's x-ratelimit-limit-* response headers on 2027-01-01:
# inkling-2-small reports 750 RPM / 150,000 TPM, but 4 turns (~96k prompt tokens)
# followed by a ~26k turn tripped 429.  Cerebras reserves a request's expected
# output from the quota before running it: max_completion_tokens, or ~16K when
# that is unset (inference-docs.cerebras.ai/support/rate-limits).  This limiter
# counts prompt tokens only, and estimate_tokens runs a little low, so 105,000
# leaves room under 150k for both.
CEREBRAS_MODEL_LIMITS: dict[str, tuple[int, int]] = {
    "inkling-2-small": (750, 105_000),
}


class RateLimiter:
    """Sliding-window rate limiter (per upstream model).

    Tracks both request count (RPM) and input tokens (TPM) over a 60-second
    window.  Token tracking is retroactive: the request that pushes past the
    TPM limit still goes through, but subsequent requests wait until budget
    frees up.

    Subclasses (e.g. GeminiRateLimiter, OpenAIRateLimiter) configure provider
    label, default limits, and optional per-model overrides.
    """

    def __init__(
        self,
        provider: str,
        *,
        default_rpm: int,
        default_tpm: int,
        model_limits: dict[str, tuple[int, int]] | None = None,
    ) -> None:
        self.provider = provider
        self.default_rpm = default_rpm
        self.default_tpm = default_tpm
        self.model_limits = model_limits or {}
        # model -> deque of [timestamp, prompt_tokens] slots
        self._windows: dict[str, deque[list[float | int]]] = {}
        # model -> asyncio.Lock
        self._locks: dict[str, asyncio.Lock] = {}
        self._last_eviction: float = time.monotonic()
        # model -> monotonic timestamp until which acquire() must wait
        # (set by block_model after upstream 429)
        self._blocked_until: dict[str, float] = {}

    def _limits_for(self, model: str) -> tuple[int, int]:
        """Return ``(rpm, tpm)`` for *model*.

        Checks the static table for an exact match, then longest-prefix match
        against the ``model_limits`` keys (handles date suffixes like
        ``gpt-4o-2024-11-20`` → ``gpt-4o``).  Falls back to defaults.
        """
        if model in self.model_limits:
            return self.model_limits[model]
        best_key: str | None = None
        for key in self.model_limits:
            if model.startswith(key) and (best_key is None or len(key) > len(best_key)):
                best_key = key
        if best_key is not None:
            return self.model_limits[best_key]
        return (self.default_rpm, self.default_tpm)

    def _get_lock(self, model: str) -> asyncio.Lock:
        if model not in self._locks:
            self._locks[model] = asyncio.Lock()
        return self._locks[model]

    def _get_window(self, model: str) -> deque[list[float | int]]:
        if model not in self._windows:
            self._windows[model] = deque()
        return self._windows[model]

    def _purge(self, window: deque[list[float | int]], now: float) -> None:
        cutoff = now - WINDOW
        while window and window[0][0] <= cutoff:
            window.popleft()

    def _maybe_evict(self, now: float, *, exclude: str) -> None:
        """Periodically remove models whose windows are empty.

        Skips models whose lock is currently held: a coroutine inside
        ``acquire()`` for that model still references the old lock/window
        objects, and evicting them would orphan its bookkeeping.
        """
        if now - self._last_eviction < _EVICT_INTERVAL:
            return
        self._last_eviction = now
        stale = [m for m, w in self._windows.items() if not w and m != exclude and not (m in self._locks and self._locks[m].locked())]
        for m in stale:
            del self._windows[m]
            self._locks.pop(m, None)
        expired_blocks = [m for m, until in self._blocked_until.items() if until <= now]
        for m in expired_blocks:
            del self._blocked_until[m]

    def block_model(self, model: str, seconds: float) -> None:
        """Block *model* for *seconds* after an upstream 429.

        All pending ``acquire()`` calls for *model* will wait until the
        block expires.  If a longer block is already active it is kept.
        """
        until = time.monotonic() + seconds
        current = self._blocked_until.get(model, 0)
        self._blocked_until[model] = max(current, until)
        LOGGER.info(
            "%s backpressure: model=%s blocked for %.1fs",
            self.provider,
            model,
            seconds,
        )

    async def acquire(self, model: str, estimated_tokens: int = 0) -> list[float | int]:
        """Wait until rate limits allow a new request, then reserve a slot.

        *estimated_tokens* is a rough pre-send token estimate used for the
        TPM check so that concurrent requests don't all bypass the limit.
        The caller should later call :meth:`record` to fill in the actual
        prompt-token count.

        Returns a mutable ``[timestamp, estimated_tokens]`` slot already
        appended to the window.
        """
        rpm_limit, tpm_limit = self._limits_for(model)

        while True:
            # Re-fetch each iteration: eviction may have replaced the lock and
            # window objects while we slept outside the lock.
            lock = self._get_lock(model)
            window = self._get_window(model)
            async with lock:
                now = time.monotonic()
                self._purge(window, now)
                self._maybe_evict(now, exclude=model)

                sleep_time = 0.0

                # Backpressure: upstream 429 blocked this model.
                blocked_until = self._blocked_until.get(model, 0)
                if now < blocked_until:
                    sleep_time = blocked_until - now

                rpm = len(window)
                tpm = sum(int(s[1]) for s in window)

                if rpm >= rpm_limit:
                    # Wait until oldest entry expires
                    sleep_time = max(sleep_time, window[0][0] - (now - WINDOW))

                if tpm + estimated_tokens >= tpm_limit:
                    # Walk entries to find when enough tokens expire
                    remaining = tpm + estimated_tokens - tpm_limit
                    # A request at or over the whole limit never brings
                    # `remaining` below 0: it waits for the last slot holding
                    # tokens to expire, then goes out alone.
                    for s in window:
                        if not s[1]:
                            continue
                        remaining -= int(s[1])
                        sleep_time = max(sleep_time, s[0] - (now - WINDOW))
                        if remaining < 0:
                            break

                if sleep_time <= 0:
                    slot: list[float | int] = [now, estimated_tokens]
                    window.append(slot)
                    return slot

                LOGGER.info(
                    "%s rate limit: model=%s waiting %.1fs (rpm=%d/%d tpm=%d+%d/%d)",
                    self.provider,
                    model,
                    sleep_time,
                    rpm,
                    rpm_limit,
                    tpm,
                    estimated_tokens,
                    tpm_limit,
                )

            # Sleep outside the lock so other models aren't blocked
            await asyncio.sleep(sleep_time)

    def record(self, slot: list[float | int], prompt_tokens: int) -> None:
        """Update a previously acquired slot with actual prompt-token usage."""
        slot[1] = prompt_tokens


class GeminiRateLimiter(RateLimiter):
    def __init__(self) -> None:
        super().__init__("Gemini", default_rpm=RPM, default_tpm=TPM)


class OpenAIRateLimiter(RateLimiter):
    def __init__(self) -> None:
        super().__init__(
            "OpenAI",
            default_rpm=5_000,
            default_tpm=800_000,
            model_limits=OPENAI_MODEL_LIMITS,
        )


class CerebrasRateLimiter(RateLimiter):
    def __init__(self) -> None:
        super().__init__(
            "Cerebras",
            default_rpm=750,
            default_tpm=1_000_000,
            model_limits=CEREBRAS_MODEL_LIMITS,
        )


def estimate_tokens(payload: dict) -> int:
    """Rough token estimate from the prompt (~4 chars per token).

    Counts message text, the tool calls replayed in assistant messages and the
    tool definitions, all of which the provider bills as prompt tokens.  Good
    enough for pre-checking TPM budgets in the rate limiter so concurrent
    requests don't all bypass the limit simultaneously.
    """
    total_chars = 0
    for key in ("tools", "functions"):
        if payload.get(key):
            total_chars += len(json.dumps(payload[key], ensure_ascii=False))
    for msg in payload.get("messages", []):
        for key in ("tool_calls", "function_call"):
            if msg.get(key):
                total_chars += len(json.dumps(msg[key], ensure_ascii=False))
        content = msg.get("content", "")
        if isinstance(content, str):
            total_chars += len(content)
        elif isinstance(content, list):
            for part in content:
                if isinstance(part, dict):
                    total_chars += len(part.get("text", ""))
    return max(1, total_chars // 4)
