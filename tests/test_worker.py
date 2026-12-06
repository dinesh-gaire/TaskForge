import threading
import time
from collections import Counter
from datetime import UTC, datetime, timedelta

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

import app.worker.tasks  # noqa: F401  (registers demo tasks in the global registry)
from app.db import SessionLocal
from app.main import app
from app.models import Job
from app.worker.registry import TaskRegistry, registry
from app.worker.runner import Worker
from tests.helpers import TENANT_A, count_by_status, insert_jobs, status_of, wait_until

# ---------- unit ----------


def test_concurrency_must_be_positive():
    with pytest.raises(ValueError):
        Worker(TaskRegistry(), concurrency=0)


def test_a_worker_cannot_be_started_twice():
    worker = Worker(TaskRegistry(), concurrency=1, poll_interval=0.05)
    worker.start()
    try:
        with pytest.raises(RuntimeError):
            worker.start()
    finally:
        worker.stop()
        assert worker.join(5)


# ---------- integration (real threads, real commits) ----------


def test_three_workers_process_1000_jobs_exactly_once(clean_jobs):
    executions: Counter = Counter()
    lock = threading.Lock()
    reg = TaskRegistry()

    @reg.register("count")
    def count(ctx, payload):
        with lock:
            executions[ctx.job_id] += 1
        return {"i": payload["i"]}

    ids = insert_jobs(1000)
    workers = [
        Worker(reg, concurrency=4, poll_interval=0.05, worker_id=f"w{i}") for i in range(3)
    ]
    for worker in workers:
        worker.start()
    try:
        assert wait_until(lambda: count_by_status("SUCCEEDED") == 1000, timeout=90)
    finally:
        for worker in workers:
            worker.stop()
        for worker in workers:
            assert worker.join(10)

    assert set(executions) == set(ids)
    assert all(times == 1 for times in executions.values()), "a job ran more than once"

    with SessionLocal() as session:
        rows = session.execute(select(Job.attempts, Job.locked_by)).all()
    assert all(attempts == 1 for attempts, _ in rows)
    assert len({locked_by for _, locked_by in rows}) > 1, "work was not shared between slots"


def test_stop_lets_the_running_job_finish_then_exits(clean_jobs):
    started = threading.Event()
    reg = TaskRegistry()

    @reg.register("slow")
    def slow(ctx, payload):
        started.set()
        time.sleep(0.5)
        return {"done": True}

    [job_id] = insert_jobs(1, task_name="slow")
    worker = Worker(reg, concurrency=1, poll_interval=0.05, worker_id="w")
    worker.start()
    assert started.wait(5)

    worker.stop()  # asked to stop while the job is mid-flight
    assert worker.join(10)
    assert status_of(job_id) == "SUCCEEDED"


def test_future_jobs_wait_until_they_are_due(clean_jobs):
    reg = TaskRegistry()
    reg.register("count")(lambda ctx, payload: {})

    [job_id] = insert_jobs(1, scheduled_at=datetime.now(UTC) + timedelta(seconds=1.5))
    worker = Worker(reg, concurrency=1, poll_interval=0.05, worker_id="w")
    worker.start()
    try:
        time.sleep(0.5)
        assert status_of(job_id) == "QUEUED"
        assert wait_until(lambda: status_of(job_id) == "SUCCEEDED", timeout=10)
    finally:
        worker.stop()
        assert worker.join(10)


def test_a_single_slot_processes_jobs_in_priority_order(clean_jobs):
    order: list[int] = []
    reg = TaskRegistry()

    @reg.register("record")
    def record(ctx, payload):
        order.append(payload["p"])

    base = datetime(2020, 1, 1, tzinfo=UTC)
    with SessionLocal() as session:
        for priority in (5, 1, 10, 3):
            session.add(
                Job(
                    tenant_id=TENANT_A,
                    task_name="record",
                    payload={"p": priority},
                    priority=priority,
                    scheduled_at=base,
                )
            )
        session.commit()

    worker = Worker(reg, concurrency=1, poll_interval=0.05, worker_id="w")
    worker.start()
    try:
        assert wait_until(lambda: count_by_status("SUCCEEDED") == 4)
    finally:
        worker.stop()
        assert worker.join(10)

    assert order == [1, 3, 5, 10]


def test_a_job_submitted_through_the_api_is_executed_by_a_worker(clean_jobs):
    client = TestClient(app)
    headers = {"X-Tenant-Id": str(TENANT_A)}

    def submit(task_name, payload=None, **extra):
        response = client.post(
            "/api/v1/jobs",
            json={"task_name": task_name, "payload": payload or {}, **extra},
            headers=headers,
        )
        assert response.status_code == 201
        return response.json()["id"]

    def fetch(job_id):
        return client.get(f"/api/v1/jobs/{job_id}", headers=headers).json()

    ok_id = submit("echo", {"hello": "world"})
    fail_id = submit("always_fail", max_attempts=1)
    unknown_id = submit("no_such_task", max_attempts=1)

    worker = Worker(registry, concurrency=2, poll_interval=0.05, worker_id="e2e")
    worker.start()
    try:
        done = ("SUCCEEDED", "FAILED", "DEAD_LETTER")
        assert wait_until(lambda: all(fetch(i)["status"] in done for i in (ok_id, fail_id, unknown_id)))
    finally:
        worker.stop()
        assert worker.join(10)

    ok = fetch(ok_id)
    assert ok["status"] == "SUCCEEDED"
    assert ok["result"] == {"echo": {"hello": "world"}}
    assert ok["attempts"] == 1

    failed = fetch(fail_id)
    assert failed["status"] == "DEAD_LETTER"
    assert failed["error_message"] == "RuntimeError: simulated failure"

    unknown = fetch(unknown_id)
    assert unknown["status"] == "DEAD_LETTER"
    assert unknown["error_message"] == "unknown task 'no_such_task'"