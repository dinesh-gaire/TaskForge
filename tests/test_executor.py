import logging
from contextlib import nullcontext

import pytest
from sqlalchemy import text

from app.models import JobStatus
from app.worker.executor import run_one
from app.worker.registry import TaskRegistry
from tests.helpers import add_job


def factory_for(session):
    """Let run_one use the test's rolled-back session without closing it."""
    return lambda: nullcontext(session)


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
    assert run_one(reg, "w1", factory_for(db_session)) is False


def test_a_successful_task_is_recorded(db_session, reg):
    job = add_job(db_session, task_name="ok", payload={"a": 1})
    assert run_one(reg, "w1", factory_for(db_session)) is True
    db_session.refresh(job)
    assert job.status == JobStatus.SUCCEEDED
    assert job.result == {"seen": {"a": 1}, "attempt": 1}
    assert job.attempts == 1
    assert job.locked_by == "w1"
    assert job.completed_at is not None
    assert job.error_message is None


def test_a_failing_task_marks_the_job_failed_without_a_traceback(db_session, reg):
    job = add_job(db_session, task_name="boom")
    assert run_one(reg, "w1", factory_for(db_session)) is True
    db_session.refresh(job)
    assert job.status == JobStatus.FAILED
    assert job.error_message == "RuntimeError: simulated failure"
    assert job.result is None


def test_an_unknown_task_fails_the_job(db_session, reg):
    job = add_job(db_session, task_name="does_not_exist")
    run_one(reg, "w1", factory_for(db_session))
    db_session.refresh(job)
    assert job.status == JobStatus.FAILED
    assert job.error_message == "unknown task 'does_not_exist'"


def test_error_messages_are_truncated(db_session, reg):
    job = add_job(db_session, task_name="huge_error")
    run_one(reg, "w1", factory_for(db_session))
    db_session.refresh(job)
    assert job.error_message.startswith("RuntimeError: xxx")
    assert len(job.error_message) <= 2000


def test_none_result_is_allowed(db_session, reg):
    job = add_job(db_session, task_name="returns_none")
    run_one(reg, "w1", factory_for(db_session))
    db_session.refresh(job)
    assert job.status == JobStatus.SUCCEEDED
    assert job.result is None


@pytest.mark.parametrize("task_name", ["returns_object", "returns_list"])
def test_unstorable_results_fail_the_job(db_session, reg, task_name):
    job = add_job(db_session, task_name=task_name)
    run_one(reg, "w1", factory_for(db_session))
    db_session.refresh(job)
    assert job.status == JobStatus.FAILED
    assert "result" in job.error_message


def test_only_one_job_is_processed_per_call(db_session, reg):
    first = add_job(db_session, task_name="ok")
    second = add_job(db_session, task_name="ok")
    run_one(reg, "w1", factory_for(db_session))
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
    assert run_one(registry, "w1", factory_for(db_session)) is True

    db_session.refresh(job)
    assert job.status == JobStatus.RUNNING
    assert job.locked_by == "someone-else"
    assert "job_finish_rejected" in [r.getMessage() for r in caplog.records]