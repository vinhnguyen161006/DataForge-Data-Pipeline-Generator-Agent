import statistics
import time
from collections.abc import Callable

from pydantic import BaseModel, Field


class TimingSamples(BaseModel):
    seconds: list[float] = Field(min_length=1)

    def median(self) -> float:
        return statistics.median(self.seconds)

    def relative_noise(self) -> float:
        """Half the interquartile range divided by the median."""
        middle = self.median()
        if len(self.seconds) == 1 or middle <= 0:
            return 0.0
        lower, _, upper = statistics.quantiles(self.seconds, n=4, method="inclusive")
        return (upper - lower) / 2 / middle


class SpeedVerdict(BaseModel):
    faster: bool
    baseline_median: float
    candidate_median: float
    relative_improvement: float
    required_improvement: float


def measure(fn: Callable[[], object], repeats: int, warmup: int = 1) -> TimingSamples:
    """Time `repeats` runs after unrecorded warmup runs."""
    if repeats < 1 or warmup < 0:
        raise ValueError("repeats must be positive and warmup cannot be negative")
    for _ in range(warmup):
        fn()
    seconds = []
    for _ in range(repeats):
        started = time.perf_counter()
        fn()
        seconds.append(time.perf_counter() - started)
    return TimingSamples(seconds=seconds)


def is_faster(
    baseline: TimingSamples, candidate: TimingSamples, min_relative_improvement: float
) -> SpeedVerdict:
    """Accept only an improvement above both the threshold and the combined measured noise."""
    before, after = baseline.median(), candidate.median()
    improvement = (before - after) / before if before > 0 else 0.0
    required = max(min_relative_improvement, baseline.relative_noise() + candidate.relative_noise())
    return SpeedVerdict(
        faster=improvement > required,
        baseline_median=before,
        candidate_median=after,
        relative_improvement=improvement,
        required_improvement=required,
    )
