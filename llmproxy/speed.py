"""Splits latency into a start-up time and a time per output token, for the trace viewer's Speed page.

The viewer picks the requests and posts their numbers here, for scipy's
statistics; nothing is read from or written to the database.
"""

import numpy as np
from fastapi import APIRouter
from pydantic import BaseModel, model_validator
from scipy import stats

router = APIRouter()

CONFIDENCE = 0.95
# With fewer requests than this, one slow reply can decide the line.
MIN_REQUESTS = 10
# Theil-Sen compares every pair, so larger groups are thinned for the slope (only).
MAX_PAIRWISE_REQUESTS = 1500

TOO_FEW = "too_few"
SAME_LENGTH = "same_length"
NOT_SIGNIFICANT = "not_significant"


class Requests(BaseModel):
    """One entry per request in each list."""

    tokens: list[float]
    latency_ms: list[float]

    @model_validator(mode="after")
    def _same_length(self) -> Requests:
        if len(self.tokens) != len(self.latency_ms):
            raise ValueError("tokens and latency_ms must have the same length")
        return self


class SpeedFitRequest(BaseModel):
    groups: list[Requests]


class SpeedLine(BaseModel):
    """latency = startup + per_token * tokens, in ms, with a 95% range for the start-up time."""

    startup: float
    startup_low: float
    startup_high: float
    per_token: float


class SpeedFit(BaseModel):
    # Only when longer output significantly takes longer; otherwise `omitted` says why not.
    line: SpeedLine | None = None
    omitted: str | None = None
    p_value: float | None = None


class SpeedFitResponse(BaseModel):
    min_requests: int = MIN_REQUESTS
    all: SpeedFit
    groups: list[SpeedFit]


def fit_speed(tokens: np.ndarray, latency: np.ndarray) -> SpeedFit:
    """Theil-Sen line, if Kendall's test finds that latency rises with output tokens.

    Both go by the typical request. Least squares would follow the few that took
    far longer than their length explains (queueing, retries), enough to give
    negative slopes and start-up times.
    """
    if tokens.size < MIN_REQUESTS:
        return SpeedFit(omitted=TOO_FEW)
    if np.ptp(tokens) == 0:
        return SpeedFit(omitted=SAME_LENGTH)

    test = stats.kendalltau(tokens, latency)
    # NaN when every latency is the same.
    p_value = float(test.pvalue) if np.isfinite(test.pvalue) else None
    if p_value is None or p_value >= 1 - CONFIDENCE or test.statistic <= 0:
        return SpeedFit(omitted=NOT_SIGNIFICANT, p_value=p_value)

    sample = np.linspace(0, tokens.size - 1, min(tokens.size, MAX_PAIRWISE_REQUESTS)).astype(int)
    if np.ptp(tokens[sample]) == 0:
        return SpeedFit(omitted=NOT_SIGNIFICANT, p_value=p_value)
    slope = stats.theilslopes(latency[sample], tokens[sample], alpha=CONFIDENCE)
    if slope.slope <= 0:
        return SpeedFit(omitted=NOT_SIGNIFICANT, p_value=p_value)

    def startup(per_token: float) -> float:
        return float(np.median(latency - per_token * tokens))

    # The start-up time is an extrapolation to zero tokens, so its range comes
    # from the slope's: the steepest plausible slope leaves the least time for it.
    line = SpeedLine(
        startup=startup(slope.slope),
        startup_low=startup(slope.high_slope),
        startup_high=startup(slope.low_slope),
        per_token=float(slope.slope),
    )
    return SpeedFit(line=line, p_value=p_value)


# Not async: FastAPI then runs it in a thread, so proxied requests aren't held up.
@router.post("/stats/speed")
def speed(body: SpeedFitRequest) -> SpeedFitResponse:
    """Fit each group of requests, and all of them together."""
    groups = [(np.array(g.tokens, dtype=float), np.array(g.latency_ms, dtype=float)) for g in body.groups]
    tokens = np.concatenate([np.empty(0), *(t for t, _ in groups)])
    latency = np.concatenate([np.empty(0), *(ms for _, ms in groups)])
    return SpeedFitResponse(all=fit_speed(tokens, latency), groups=[fit_speed(t, ms) for t, ms in groups])
