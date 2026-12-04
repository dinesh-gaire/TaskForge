import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.models import Job, JobStatus
from app.repositories.job_repository import JobFilters, JobRepository
from app.schemas.job import JobCreate
from app.services.errors import (
    IdempotencyConflictError,
    InvalidInputError,
    JobNotFoundError,
    JobStateConflictError,
)
from app.services.hashing import compute_request_hash
from app.services.job_service import JobService
from tests.helpers import TENANT_A, TENANT_B, add_job

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def body(**overrides) -> JobCreate:
    data = {"task_name": "send_email", "payload": {"to": "a@example.com"}}
    data.update(overrides)
    return JobCreate(**data)


def count_jobs(session) -> int:
    return session.scalar(select(func.count()).select_from(Job))


# ---------- create ----------


def test_create_job_persists_job_and_request_hash(db_session):
    job, created = JobService(db_session).create_job(TENANT_A, body(idempotency_key="k1"))
    assert created is True
    assert job.status == JobStatus.QUEUED
    assert job.request_hash == compute_request_hash(body(idempotency_key="k1"))


def test_repeating_the_same_request_returns_the_original_job(db_session):
    svc = JobService(db_session)
    first, created_first = svc.create_job(TENANT_A, body(idempotency_key="k1"))
    second, created_second = svc.create_job(TENANT_A, body(idempotency_key="k1"))
    assert (created_first, created_second) == (True, False)
    assert first.id == second.id
    assert count_jobs(db_session) == 1


def test_same_key_with_a_different_request_is_a_conflict(db_session):
    svc = JobService(db_session)
    svc.create_job(TENANT_A, body(idempotency_key="k1"))
    with pytest.raises(IdempotencyConflictError):
        svc.create_job(
            TENANT_A, body(idempotency_key="k1", payload={"to": "someone-else@example.com"})
        )
    assert count_jobs(db_session) == 1


def test_idempotency_keys_are_scoped_per_tenant(db_session):
    svc = JobService(db_session)
    a, _ = svc.create_job(TENANT_A, body(idempotency_key="k1"))
    b, created = svc.create_job(TENANT_B, body(idempotency_key="k1"))
    assert created is True
    assert a.id != b.id


# ---------- get ----------


def test_get_job(db_session):
    job = add_job(db_session)
    assert JobService(db_session).get_job(TENANT_A, job.id).id == job.id


def test_get_job_hides_other_tenants_and_missing_jobs(db_session):
    job = add_job(db_session, TENANT_A)
    svc = JobService(db_session)
    with pytest.raises(JobNotFoundError):
        svc.get_job(TENANT_B, job.id)
    with pytest.raises(JobNotFoundError):
        svc.get_job(TENANT_A, uuid.uuid4())


# ---------- list ----------


def test_list_jobs_pages_through_opaque_cursors(db_session):
    expected = [add_job(db_session, created_at=BASE + timedelta(minutes=i)).id for i in range(5)]
    svc = JobService(db_session)

    seen, cursor = [], None
    while True:
        result = svc.list_jobs(TENANT_A, limit=2, cursor=cursor)
        seen.extend(j.id for j in result.items)
        if result.next_cursor is None:
            break
        assert isinstance(result.next_cursor, str)
        cursor = result.next_cursor

    assert seen == list(reversed(expected))


def test_list_jobs_applies_filters(db_session):
    add_job(db_session, status="QUEUED")
    done = add_job(db_session, status="SUCCEEDED")
    result = JobService(db_session).list_jobs(TENANT_A, JobFilters(status=JobStatus.SUCCEEDED))
    assert [j.id for j in result.items] == [done.id]


def test_list_jobs_rejects_a_garbage_cursor(db_session):
    with pytest.raises(InvalidInputError):
        JobService(db_session).list_jobs(TENANT_A, cursor="not-a-cursor")


def test_list_jobs_clamps_the_limit(db_session):
    for i in range(3):
        add_job(db_session, created_at=BASE + timedelta(minutes=i))
    svc = JobService(db_session)
    assert len(svc.list_jobs(TENANT_A, limit=0).items) == 1
    assert len(svc.list_jobs(TENANT_A, limit=10_000).items) == 3


# ---------- cancel ----------


def test_cancel_queued_job(db_session):
    job = add_job(db_session)
    cancelled = JobService(db_session).cancel_job(TENANT_A, job.id)
    assert cancelled.status == JobStatus.CANCELLED
    assert cancelled.completed_at is not None


def test_cancelling_twice_is_idempotent(db_session):
    job = add_job(db_session)
    svc = JobService(db_session)
    first = svc.cancel_job(TENANT_A, job.id)
    completed_at = first.completed_at
    second = svc.cancel_job(TENANT_A, job.id)
    assert second.status == JobStatus.CANCELLED
    assert second.completed_at == completed_at


@pytest.mark.parametrize("status", ["SUCCEEDED", "FAILED", "DEAD_LETTER"])
def test_cannot_cancel_a_finished_job(db_session, status):
    job = add_job(db_session, status=status)
    with pytest.raises(JobStateConflictError) as exc:
        JobService(db_session).cancel_job(TENANT_A, job.id)
    assert exc.value.current_status == status
    db_session.refresh(job)
    assert job.status == status


def test_a_retry_scheduled_job_is_cancelled_immediately(db_session):
    job = add_job(db_session, status="RETRY_SCHEDULED", attempts=1)
    cancelled = JobService(db_session).cancel_job(TENANT_A, job.id)
    assert cancelled.status == JobStatus.CANCELLED


def test_cancelling_a_running_job_only_requests_cancellation(db_session):
    job = add_job(db_session, status="RUNNING", attempts=1, locked_by="w/0")
    result = JobService(db_session).cancel_job(TENANT_A, job.id)
    assert result.status == JobStatus.RUNNING
    assert result.cancel_requested is True
    assert result.completed_at is None


def test_reprocess_requeues_a_dead_letter_job_with_fresh_attempts(db_session):
    job = add_job(
        db_session,
        status="DEAD_LETTER",
        attempts=3,
        error_message="boom",
        locked_by="w/0",
        completed_at=datetime.now(UTC),
    )
    result = JobService(db_session).reprocess_job(TENANT_A, job.id)
    assert result.status == JobStatus.QUEUED
    assert result.attempts == 0
    assert result.error_message is None
    assert result.locked_by is None
    assert result.completed_at is None
    assert result.cancel_requested is False


@pytest.mark.parametrize(
    "status", ["QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "RETRY_SCHEDULED"]
)
def test_only_dead_letter_jobs_can_be_reprocessed(db_session, status):
    job = add_job(db_session, status=status, attempts=1)
    with pytest.raises(JobStateConflictError):
        JobService(db_session).reprocess_job(TENANT_A, job.id)


def test_reprocess_hides_missing_and_foreign_jobs(db_session):
    job = add_job(db_session, TENANT_A, status="DEAD_LETTER", attempts=3)
    svc = JobService(db_session)
    with pytest.raises(JobNotFoundError):
        svc.reprocess_job(TENANT_B, job.id)
    with pytest.raises(JobNotFoundError):
        svc.reprocess_job(TENANT_A, uuid.uuid4())


def test_list_attempts_returns_the_history_and_hides_foreign_jobs(db_session):
    job = add_job(db_session)
    JobRepository(db_session).claim_next("w1/0")
    svc = JobService(db_session)
    attempts = svc.list_attempts(TENANT_A, job.id)
    assert [a.attempt_number for a in attempts] == [1]
    with pytest.raises(JobNotFoundError):
        svc.list_attempts(TENANT_B, job.id)


def test_cancel_missing_job(db_session):
    with pytest.raises(JobNotFoundError):
        JobService(db_session).cancel_job(TENANT_A, uuid.uuid4())


def test_cancel_cannot_touch_another_tenants_job(db_session):
    job = add_job(db_session, TENANT_A)
    with pytest.raises(JobNotFoundError):
        JobService(db_session).cancel_job(TENANT_B, job.id)
    db_session.refresh(job)
    assert job.status == JobStatus.QUEUED