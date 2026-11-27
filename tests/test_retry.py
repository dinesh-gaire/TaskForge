import random

import pytest

from app.config import get_settings
from app.models.enums import JobStatus
from app.services.retry import RetryPolicy, decide_after_failure

NO_JITTER = RetryPolicy(base_delay=5.0, factor=2.0, max_delay=3600.0, jitter_ratio=0.0)


def test_exponential_growth_without_jitter():
    assert [NO_JITTER.delay_for(n) for n in range(1, 5)] == [5.0, 10.0, 20.0, 40.0]


def test_delay_is_capped():
    policy = RetryPolicy(base_delay=5.0, factor=2.0, max_delay=30.0, jitter_ratio=0.0)
    assert policy.delay_for(10) == 30.0


def test_huge_attempt_numbers_do_not_overflow():
    assert NO_JITTER.delay_for(5000) == 3600.0


def test_jitter_stays_within_bounds_and_varies():
    policy = RetryPolicy(base_delay=10.0, factor=2.0, max_delay=3600.0, jitter_ratio=0.2)
    rng = random.Random(42)
    delays = [policy.delay_for(1, rng) for _ in range(200)]
    assert all(8.0 <= d <= 12.0 for d in delays)
    assert len(set(delays)) > 100


def test_jitter_never_exceeds_the_cap():
    policy = RetryPolicy(base_delay=100.0, factor=2.0, max_delay=100.0, jitter_ratio=0.5)
    rng = random.Random(1)
    assert all(policy.delay_for(3, rng) <= 100.0 for _ in range(200))


@pytest.mark.parametrize(
    ("attempt", "max_attempts", "permanent", "expected"),
    [
        (1, 3, False, JobStatus.RETRY_SCHEDULED),
        (2, 3, False, JobStatus.RETRY_SCHEDULED),
        (3, 3, False, JobStatus.DEAD_LETTER),
        (1, 1, False, JobStatus.DEAD_LETTER),
        (1, 3, True, JobStatus.FAILED),
        (3, 3, True, JobStatus.FAILED),
    ],
)
def test_decision_table(attempt, max_attempts, permanent, expected):
    decision = decide_after_failure(
        attempt=attempt, max_attempts=max_attempts, permanent=permanent, policy=NO_JITTER
    )
    assert decision.status == expected


def test_only_retries_carry_a_delay():
    retry = decide_after_failure(attempt=2, max_attempts=3, permanent=False, policy=NO_JITTER)
    assert retry.retry_delay == 10.0
    dead = decide_after_failure(attempt=3, max_attempts=3, permanent=False, policy=NO_JITTER)
    assert dead.retry_delay is None


def test_policy_reads_its_defaults_from_settings():
    assert RetryPolicy.from_settings().base_delay == get_settings().retry_base_delay_seconds