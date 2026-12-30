import numpy as np
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from llmproxy import speed
from llmproxy.speed import fit_speed


def _requests(n: int, noise_ms: float = 0) -> tuple[np.ndarray, np.ndarray]:
    """Requests that take 1.5s to start and 10ms per token."""
    rng = np.random.default_rng(1)
    tokens = rng.integers(10, 1000, n).astype(float)
    return tokens, 1500 + 10 * tokens + rng.normal(0, noise_ms, n)


def test_recovers_an_exact_line():
    fit = fit_speed(*_requests(50))
    assert fit.omitted is None
    assert fit.p_value < 0.001
    assert fit.line.startup == pytest.approx(1500)
    assert fit.line.per_token == pytest.approx(10)


def test_ignores_a_few_very_slow_requests():
    tokens, latency = _requests(100, noise_ms=100)
    latency[np.argsort(tokens)[:5]] += 120_000
    fit = fit_speed(tokens, latency)
    assert fit.line.startup == pytest.approx(1500, abs=150)
    assert fit.line.per_token == pytest.approx(10, abs=0.5)


def test_range_contains_the_startup_time_and_thinning_keeps_it():
    fit = fit_speed(*_requests(speed.MAX_PAIRWISE_REQUESTS * 3, noise_ms=500))
    assert fit.line.startup_low < fit.line.startup < fit.line.startup_high
    assert fit.line.startup == pytest.approx(1500, abs=100)


@pytest.mark.parametrize(
    ("tokens", "latency", "reason"),
    [
        (np.arange(9.0), np.arange(9.0), speed.TOO_FEW),
        (np.empty(0), np.empty(0), speed.TOO_FEW),
        (np.full(20, 5.0), np.arange(20.0), speed.SAME_LENGTH),
        (np.arange(20.0), np.full(20, 5.0), speed.NOT_SIGNIFICANT),
        # Significant, but the wrong way round.
        (np.arange(20.0), -np.arange(20.0), speed.NOT_SIGNIFICANT),
    ],
)
def test_says_why_a_line_is_omitted(tokens, latency, reason):
    fit = fit_speed(tokens, latency)
    assert fit.line is None
    assert fit.omitted == reason


def test_a_noisy_trend_needs_enough_requests():
    assert fit_speed(*_requests(12, noise_ms=20_000)).omitted == speed.NOT_SIGNIFICANT
    assert fit_speed(*_requests(1000, noise_ms=20_000)).line is not None


def test_endpoint_fits_each_group_and_all_together():
    app = FastAPI()
    app.include_router(speed.router)
    client = TestClient(app)
    tokens, latency = _requests(40)
    groups = [
        {"tokens": tokens.tolist(), "latency_ms": latency.tolist()},
        {"tokens": [1, 2], "latency_ms": [3, 4]},
    ]
    body = client.post("/stats/speed", json={"groups": groups}).json()
    assert body["groups"][0]["line"]["per_token"] == pytest.approx(10)
    assert body["groups"][1] == {"line": None, "omitted": speed.TOO_FEW, "p_value": None}
    assert body["all"]["line"] is not None
    assert body["min_requests"] == speed.MIN_REQUESTS

    empty = client.post("/stats/speed", json={"groups": []})
    assert empty.json()["all"]["omitted"] == speed.TOO_FEW
    uneven = client.post("/stats/speed", json={"groups": [{"tokens": [1], "latency_ms": []}]})
    assert uneven.status_code == 422
