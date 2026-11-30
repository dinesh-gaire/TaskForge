import time
import uuid
from collections.abc import Callable

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db import SessionLocal
from app.models import Job, JobAttempt

TENANT_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
TENANT_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


def add_job(session: Session, tenant_id: uuid.UUID = TENANT_A, **overrides) -> Job:
    """Insert a job directly (bypassing the repository) so tests control every column."""
    values = {"tenant_id": tenant_id, "task_name": "send_email", "payload": {}}
    values.update(overrides)
    job = Job(**values)
    session.add(job)
    session.flush()
    return job


def attempts_for(session: Session, job_id: uuid.UUID) -> list[JobAttempt]:
    stmt = (
        select(JobAttempt)
        .where(JobAttempt.job_id == job_id)
        .order_by(JobAttempt.attempt_number, JobAttempt.started_at)
        .execution_options(populate_existing=True)
    )
    return list(session.execute(stmt).scalars())


# ----- helpers for tests that use real commits (with the clean_jobs fixture) -----


def insert_jobs(n: int, task_name: str = "count", **fields) -> list[uuid.UUID]:
    with SessionLocal() as session:
        jobs = [
            Job(tenant_id=TENANT_A, task_name=task_name, payload={"i": i}, **fields)
            for i in range(n)
        ]
        session.add_all(jobs)
        session.commit()
        return [job.id for job in jobs]


def count_by_status(status: str) -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(Job).where(Job.status == status))


def load_job(job_id: uuid.UUID) -> Job:
    with SessionLocal() as session:
        return session.get(Job, job_id)


def status_of(job_id: uuid.UUID) -> str:
    return load_job(job_id).status


def load_attempts(job_id: uuid.UUID) -> list[JobAttempt]:
    with SessionLocal() as session:
        return attempts_for(session, job_id)


def wait_until(predicate: Callable[[], bool], timeout: float = 30.0, interval: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return False