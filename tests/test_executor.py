import logging
from contextlib import nullcontext

import pytest
from sqlalchemy import text

from app.models import JobStatus
from app.services.retry import RetryPolicy
from app.worker.executor import run_one
from app.worker.heartbeat import RunTracker
from app.worker.registry import PermanentFailure, TaskCancelled, TaskRegistry
from tests.helpers import add_job, attempts_for

FAST = RetryPolicy(base_delay=0.1, factor=2.0, max_delay=1.0, jitter_ratio=0.0)


def process(session, registry, worker_id="w1", tracker=None) -> bool:
    """Run one job using the test's rolled-back session (never closed by run_one)."""
    return run_one(registry, worker_id, lambda: nullcontext(session), policy=FAST, tracker=tracker)


@pytest.fixture
def reg():
    registry = TaskRegistry()

    @registry.register("ok")
    def ok(ctx, payload):
        return {"seen": payload, "attempt": ctx.attempt}

    @registry.register("boom")
    def boom(ctx, payload):
        raise RuntimeError("simulated failure")

    @registry.register("huge_error")
    def huge_error(ctx, payload):
        raise RuntimeError("x" * 5000)

    @registry.register("permanent")
    def permanent(ctx, payload):
        raise PermanentFailure("bad input, never retry")

    @registry.register("cancelled")
    def cancelled(ctx, payload):
        raise TaskCancelled("stopped")

    @registry.register("returns_none")
    def returns_none(ctx, payload):
        return None

    @registry.register("returns_object")
    def returns_object(ctx, payload):
        return {"x": object()}

    @registry.register("returns_list")
    def returns_list(ctx, payload):
        return [1, 2, 3]

    return registry


def test_returns_false_when_there_is_no_job(db_session, reg):
    assert process(db_session, reg) is False


def test_a_successful_task_is_recorded(db_session, reg):
    job = add_job(db_session, task_name="ok", payload={"a": 1})
    assert process(db_session, reg) is True
    db_session.refresh(job)
    assert job.status == JobStatus.SUCCEEDED
    assert job.result == {"seen": {"a": 1}, "attempt": 1}
    assert job.attempts == 1
    assert job.locked_by == "w1"
    assert job.completed_at is not None
    assert job.error_message is None

    [attempt] = attempts_for(db_session, job.id)
    assert attempt.outcome == "SUCCEEDED"
    assert attempt.duration_ms is not None


def test_a_failing_task_is_scheduled_for_a_retry(db_session, reg):
    job = add_job(db_session, task_name="boom", max_attempts=3)
    process(db_session, reg)
    db_session.refresh(job)
    assert job.status == JobStatus.RETRY_SCHEDULED
    assert job.error_message == "RuntimeError: simulated failure"
    assert job.completed_at is None
    assert job.scheduled_at > job.created_at  # pushed into the future by the backoff

    [attempt] = attempts_for(db_session, job.id)
    assert attempt.outcome == "FAILED"
    assert attempt.error_message == "RuntimeError: simulated failure"


def test_the_last_failed_attempt_dead_letters_the_job(db_session, reg):
    job = add_job(db_session, task_name="boom", max_attempts=1)
    process(db_session, reg)
    db_session.refresh(job)
    assert job.status == JobStatus.DEAD_LETTER
    assert job.attempts == 1
    assert job.completed_at is not None


def test_a_permanent_failure_is_never_retried(db_session, reg):
    job = add_job(db_session, task_name="permanent", max_attempts=5)
    process(db_session, reg)
    db_session.refresh(job)
    assert job.status == JobStatus.FAILED
    assert job.error_message == "PermanentFailure: bad input, never retry"
    assert job.attempts == 1


@pytest.mark.parametrize(
    ("max_attempts", "expected"),
    [(3, JobStatus.RETRY_SCHEDULED), (1, JobStatus.DEAD_LETTER)],
)
def test_an_unknown_task_is_retried_then_dead_lettered(db_session, reg, max_attempts, expected):
    job = add_job(db_session, task_name="does_not_exist", max_attempts=max_attempts)
    process(db_session, reg)
    db_session.refresh(job)
    assert job.status == expected
    assert job.error_message == "unknown task 'does_not_exist'"


def test_a_task_that_stops_on_cancellation_ends_cancelled(db_session, reg):
    job = add_job(db_session, task_name="cancelled")
    process(db_session, reg)
    db_session.refresh(job)
    assert job.status == JobStatus.CANCELLED
    assert job.completed_at is not None
    assert attempts_for(db_session, job.id)[0].outcome == "CANCELLED"


def test_error_messages_are_truncated(db_session, reg):
    job = add_job(db_session, task_name="huge_error")
    process(db_session, reg)
    db_session.refresh(job)
    assert job.error_message.startswith("RuntimeError: xxx")
    assert len(job.error_message) <= 2000


def test_none_result_is_allowed(db_session, reg):
    job = add_job(db_session, task_name="returns_none")
    process(db_session, reg)
    db_session.refresh(job)
    assert job.status == JobStatus.SUCCEEDED
    assert job.result is None


@pytest.mark.parametrize("task_name", ["returns_object", "returns_list"])
def test_unstorable_results_fail_the_job_permanently(db_session, reg, task_name):
    job = add_job(db_session, task_name=task_name, max_attempts=5)
    process(db_session, reg)
    db_session.refresh(job)
    assert job.status == JobStatus.FAILED
    assert "result" in job.error_message


def test_only_one_job_is_processed_per_call(db_session, reg):
    first = add_job(db_session, task_name="ok")
    second = add_job(db_session, task_name="ok")
    process(db_session, reg)
    db_session.refresh(first)
    db_session.refresh(second)
    assert sorted([first.status, second.status]) == ["QUEUED", "SUCCEEDED"]


def test_a_lost_lock_is_never_overwritten(db_session, caplog):
    caplog.set_level(logging.INFO)
    registry = TaskRegistry()

    @registry.register("steal")
    def steal(ctx, payload):
        # Simulate another party taking over the job while this task runs.
        db_session.execute(
            text("UPDATE jobs SET locked_by = 'someone-else' WHERE id = :id"),
            {"id": ctx.job_id},
        )
        return {"done": True}

    job = add_job(db_session, task_name="steal")
    assert process(db_session, registry) is True

    db_session.refresh(job)
    assert job.status == JobStatus.RUNNING
    assert job.locked_by == "someone-else"
    assert "job_finish_rejected" in [r.getMessage() for r in caplog.records]
    assert attempts_for(db_session, job.id)[0].finished_at is None


def test_the_task_sees_cancellation_through_the_tracker(db_session):
    tracker = RunTracker()
    registry = TaskRegistry()

    @registry.register("polite")
    def polite(ctx, payload):
        # What the heartbeat does when it sees cancel_requested on the job:
        for handle in tracker.snapshot():
            handle.cancel_event.set()
        ctx.raise_if_cancelled()
        return {"unreachable": True}

    job = add_job(db_session, task_name="polite")
    process(db_session, registry, tracker=tracker)
    db_session.refresh(job)
    assert job.status == JobStatus.CANCELLED
    assert tracker.snapshot() == []  # the job is deregistered once it ends