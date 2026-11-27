import random
from dataclasses import dataclass

from app.config import get_settings
from app.models.enums import JobStatus


@dataclass(frozen=True)
class RetryPolicy:
    base_delay: float = 5.0
    factor: float = 2.0
    max_delay: float = 3600.0
    jitter_ratio: float = 0.2

    def delay_for(self, attempt: int, rng: random.Random | None = None) -> float:
        """Seconds to wait after failed attempt number `attempt` (1-based)."""
        exponent = min(max(attempt - 1, 0), 62)  # cap the exponent: no float overflow
        delay = min(self.max_delay, self.base_delay * self.factor**exponent)
        if self.jitter_ratio > 0:
            source = rng or random
            delay *= source.uniform(1 - self.jitter_ratio, 1 + self.jitter_ratio)
        return min(self.max_delay, max(0.0, delay))

    @classmethod
    def from_settings(cls) -> "RetryPolicy":
        settings = get_settings()
        return cls(
            base_delay=settings.retry_base_delay_seconds,
            factor=settings.retry_factor,
            max_delay=settings.retry_max_delay_seconds,
            jitter_ratio=settings.retry_jitter_ratio,
        )


@dataclass(frozen=True)
class FailureDecision:
    status: JobStatus
    retry_delay: float | None


def decide_after_failure(
    *, attempt: int, max_attempts: int, permanent: bool, policy: RetryPolicy
) -> FailureDecision:
    if permanent:
        return FailureDecision(JobStatus.FAILED, None)
    if attempt < max_attempts:
        return FailureDecision(JobStatus.RETRY_SCHEDULED, policy.delay_for(attempt))
    return FailureDecision(JobStatus.DEAD_LETTER, None)