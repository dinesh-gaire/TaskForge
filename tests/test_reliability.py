import threading
import time
from collections import Counter

from fastapi.testclient import TestClient
from sqlalchemy import text

import app.worker.tasks  # noqa: F401  (registers demo tasks in the global registry)
from app.db import SessionLocal
from app.main import app
from app.models import JobStatus
from app.repositories.job_repository import JobRepository
from app.scheduler.runner import Scheduler
from app.services.retry import RetryPolicy
from app.worker.registry import PermanentFailure, TaskRegistry, registry
from app.worker.runner import Worker
from tests.helpers import (
    TENANT_A,
    insert_jobs,
    load_attempts,
    load_job,
    status_of,
    wait_until,
)

FAST = RetryPolicy(base_delay=0.1, factor=2.0, max_delay=1.0, jitter_ratio=0.0)


def make_worker(reg, **kwargs) -> Worker:
    defaults = {
        "concurrency": 1,
        "poll_interval": 0.05,
        "worker_id": "w",
        "retry_policy": FAST,
        "heartbeat_interval": 0.2,
    }
    return Worker(reg, **{**defaults, **kwargs})


def stop_and_join(worker: Worker) -> None:
    worker.stop()
    assert worker.join(10)


def test_a_flaky_task_is_retried_with_backoff_until_it_succeeds(clean_jobs):
    calls: Counter = Counter()
    lock = threading.Lock()
    reg = TaskRegistry()

    @reg.register("flaky")
    def flaky(ctx, payload):
        with lock:
            calls[ctx.job_id] += 1
            n = calls[ctx.job_id]
        if n < 3:
            raise RuntimeError(f"transient failure {n}")
        return {"succeeded_on_attempt": n}

    [job_id] = insert_jobs(1, task_name="flaky", max_attempts=5)
    worker = make_worker(reg)
    worker.start()
    try:
        assert wait_until(lambda: status_of(job_id) == "SUCCEEDED", timeout=20)
    finally:
        stop_and_join(worker)

    job = load_job(job_id)
    assert job.attempts == 3
    assert job.result == {"succeeded_on_attempt": 3}

    attempts = load_attempts(job_id)
    assert [a.outcome for a in attempts] == ["FAILED", "FAILED", "SUCCEEDED"]
    assert "transient failure 1" in attempts[0].error_message
    assert "transient failure 2" in attempts[1].error_message


def test_a_job_that_always_fails_ends_in_the_dead_letter_state(clean_jobs):
    reg = TaskRegistry()

    @reg.register("boom")
    def boom(ctx, payload):
        raise RuntimeError("simulated failure")

    [job_id] = insert_jobs(1, task_name="boom", max_attempts=3)
    worker = make_worker(reg)
    worker.start()
    try:
        assert wait_until(lambda: status_of(job_id) == "DEAD_LETTER", timeout=20)
    finally:
        stop_and_join(worker)

    job = load_job(job_id)
    assert job.attempts == 3
    assert job.error_message == "RuntimeError: simulated failure"
    assert job.completed_at is not None
    assert [a.outcome for a in load_attempts(job_id)] == ["FAILED", "FAILED", "FAILED"]


def test_a_permanent_failure_is_not_retried_even_with_attempts_left(clean_jobs):
    reg = TaskRegistry()

    @reg.register("bad_input")
    def bad_input(ctx, payload):
        raise PermanentFailure("invalid payload")

    [job_id] = insert_jobs(1, task_name="bad_input", max_attempts=5)
    worker = make_worker(reg)
    worker.start()
    try:
        assert wait_until(lambda: status_of(job_id) == "FAILED", timeout=10)
    finally:
        stop_and_join(worker)

    assert load_job(job_id).attempts == 1


def test_a_job_orphaned_by_a_crashed_worker_is_recovered_and_finished(clean_jobs):
    reg = TaskRegistry()
    reg.register("count")(lambda ctx, payload: {"ran_on_attempt": ctx.attempt})
    [job_id] = insert_jobs(1)

    # A worker claims the job... and then "dies": it never heartbeats or finishes.
    with SessionLocal() as session:
        JobRepository(session).claim_next("dead-worker/0")
        session.commit()
        session.execute(
            text("UPDATE jobs SET heartbeat_at = now() - interval '10 minutes' WHERE id = :id"),
            {"id": job_id},
        )
        session.commit()
    assert status_of(job_id) == "RUNNING"

    scheduler = Scheduler(interval=0.1, stale_after=30.0, policy=FAST)
    assert scheduler.tick() == 1
    assert status_of(job_id) == "RETRY_SCHEDULED"

    # The "dead" worker wakes up late and tries to report success: fenced out.
    with SessionLocal() as session:
        late = JobRepository(session).finish_attempt(
            job_id,
            worker_id="dead-worker/0",
            attempt=1,
            new_status=JobStatus.SUCCEEDED,
            result={"late": True},
        )
        session.commit()
    assert late is None

    worker = make_worker(reg)
    worker.start()
    try:
        assert wait_until(lambda: status_of(job_id) == "SUCCEEDED", timeout=10)
    finally:
        stop_and_join(worker)

    job = load_job(job_id)
    assert job.attempts == 2
    assert job.result == {"ran_on_attempt": 2}
    assert [a.outcome for a in load_attempts(job_id)] == ["WORKER_LOST", "SUCCEEDED"]


def test_heartbeats_keep_a_long_running_job_from_being_recovered(clean_jobs):
    reg = TaskRegistry()

    @reg.register("long")
    def long_task(ctx, payload):
        time.sleep(2.0)
        return {"ok": True}

    [job_id] = insert_jobs(1, task_name="long")
    worker = make_worker(reg)
    scheduler = Scheduler(interval=0.2, stale_after=1.0, policy=FAST)
    worker.start()
    try:
        assert wait_until(lambda: status_of(job_id) == "RUNNING", timeout=5)
        recovered = 0
        deadline = time.monotonic() + 1.6  # longer than stale_after: only heartbeats save it
        while time.monotonic() < deadline:
            recovered += scheduler.tick()
            time.sleep(0.2)
        assert recovered == 0
        assert wait_until(lambda: status_of(job_id) == "SUCCEEDED", timeout=10)
    finally:
        stop_and_join(worker)

    assert load_job(job_id).attempts == 1


def test_a_running_job_is_cancelled_cooperatively(clean_jobs):
    client = TestClient(app)
    headers = {"X-Tenant-Id": str(TENANT_A)}
    job_id = client.post(
        "/api/v1/jobs",
        json={"task_name": "sleep", "payload": {"seconds": 30}},
        headers=headers,
    ).json()["id"]

    worker = make_worker(registry)
    worker.start()
    try:
        assert wait_until(lambda: status_of(job_id) == "RUNNING", timeout=10)
        response = client.post(f"/api/v1/jobs/{job_id}/cancel", headers=headers)
        assert response.status_code == 202
        assert response.json()["status"] == "RUNNING"
        assert wait_until(lambda: status_of(job_id) == "CANCELLED", timeout=10)
    finally:
        stop_and_join(worker)

    assert [a.outcome for a in load_attempts(job_id)] == ["CANCELLED"]


def test_a_task_that_ignores_cancellation_still_finishes_honestly(clean_jobs):
    started = threading.Event()
    reg = TaskRegistry()

    @reg.register("stubborn")
    def stubborn(ctx, payload):
        started.set()
        time.sleep(0.8)  # never checks ctx.cancel_event
        return {"finished": True}

    [job_id] = insert_jobs(1, task_name="stubborn")
    worker = make_worker(reg)
    worker.start()
    try:
        assert started.wait(5)
        with SessionLocal() as session:
            from app.services.job_service import JobService

            JobService(session).cancel_job(TENANT_A, job_id)
        assert wait_until(lambda: status_of(job_id) == "SUCCEEDED", timeout=10)
    finally:
        stop_and_join(worker)

    job = load_job(job_id)
    assert job.cancel_requested is True  # requested, but real work was already done
    assert job.result == {"finished": True}