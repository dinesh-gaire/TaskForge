from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text

from app.models import JobStatus
from app.repositories.job_repository import JobRepository
from tests.helpers import TENANT_A, TENANT_B, add_job, attempts_for

PAST = datetime(2020, 1, 1, tzinfo=UTC)


# ---------- claim_next ----------


def test_claim_returns_none_when_nothing_is_queued(db_session):
    assert JobRepository(db_session).claim_next("w1") is None


def test_claim_marks_the_job_running_and_records_the_worker(db_session):
    job = add_job(db_session)
    claimed = JobRepository(db_session).claim_next("w1")
    assert claimed.id == job.id
    assert claimed.status == JobStatus.RUNNING
    assert claimed.attempts == 1
    assert claimed.locked_by == "w1"
    assert claimed.started_at is not None
    assert claimed.heartbeat_at is not None


def test_a_claimed_job_is_not_claimed_again(db_session):
    add_job(db_session)
    repo = JobRepository(db_session)
    assert repo.claim_next("w1") is not None
    assert repo.claim_next("w2") is None


def test_claims_most_urgent_first_then_oldest(db_session):
    low = add_job(db_session, priority=9, scheduled_at=PAST)
    urgent_newer = add_job(db_session, priority=1, scheduled_at=PAST + timedelta(hours=1))
    urgent_older = add_job(db_session, priority=1, scheduled_at=PAST)
    repo = JobRepository(db_session)
    order = [repo.claim_next("w").id for _ in range(3)]
    assert order == [urgent_older.id, urgent_newer.id, low.id]


def test_jobs_scheduled_in_the_future_are_not_claimed(db_session):
    add_job(db_session, scheduled_at=datetime.now(UTC) + timedelta(days=1))
    assert JobRepository(db_session).claim_next("w1") is None


@pytest.mark.parametrize("status", ["RUNNING", "SUCCEEDED", "FAILED", "CANCELLED", "DEAD_LETTER"])
def test_only_queued_or_retry_scheduled_jobs_are_claimed(db_session, status):
    add_job(db_session, status=status)
    assert JobRepository(db_session).claim_next("w1") is None


def test_due_retry_scheduled_jobs_are_claimed(db_session):
    job = add_job(db_session, status="RETRY_SCHEDULED", attempts=1, scheduled_at=PAST)
    claimed = JobRepository(db_session).claim_next("w1")
    assert claimed.id == job.id
    assert claimed.attempts == 2


def test_retry_scheduled_jobs_wait_for_their_delay(db_session):
    add_job(
        db_session,
        status="RETRY_SCHEDULED",
        attempts=1,
        scheduled_at=datetime.now(UTC) + timedelta(hours=1),
    )
    assert JobRepository(db_session).claim_next("w1") is None


def test_claiming_opens_exactly_one_attempt_record(db_session):
    job = add_job(db_session)
    JobRepository(db_session).claim_next("w1/0")
    [attempt] = attempts_for(db_session, job.id)
    assert attempt.attempt_number == 1
    assert attempt.worker_id == "w1/0"
    assert attempt.finished_at is None
    assert attempt.outcome is None


def test_finish_schedules_a_retry_without_completing_the_job(db_session):
    job = claimed_job(db_session)
    done = JobRepository(db_session).finish_attempt(
        job.id,
        worker_id="w1",
        attempt=1,
        new_status=JobStatus.RETRY_SCHEDULED,
        error_message="boom",
        retry_delay=60.0,
    )
    assert done.status == JobStatus.RETRY_SCHEDULED
    assert done.scheduled_at - done.updated_at >= timedelta(seconds=59)
    assert done.completed_at is None
    assert done.error_message == "boom"


def test_finish_closes_the_attempt_record(db_session):
    job = claimed_job(db_session)
    JobRepository(db_session).finish_attempt(
        job.id,
        worker_id="w1",
        attempt=1,
        new_status=JobStatus.DEAD_LETTER,
        error_message="boom",
        duration_ms=120,
    )
    [attempt] = attempts_for(db_session, job.id)
    assert attempt.finished_at is not None
    assert attempt.outcome == "FAILED"
    assert attempt.duration_ms == 120
    assert attempt.error_message == "boom"


def test_a_rejected_finish_leaves_the_attempt_open(db_session):
    job = claimed_job(db_session, "w1")
    result = JobRepository(db_session).finish_attempt(
        job.id, worker_id="intruder", attempt=1, new_status=JobStatus.SUCCEEDED
    )
    assert result is None
    assert attempts_for(db_session, job.id)[0].finished_at is None


def test_a_job_with_no_attempts_left_is_not_claimed(db_session):
    add_job(db_session, attempts=3, max_attempts=3)
    assert JobRepository(db_session).claim_next("w1") is None


def test_workers_claim_jobs_from_every_tenant(db_session):
    add_job(db_session, TENANT_A)
    add_job(db_session, TENANT_B)
    repo = JobRepository(db_session)
    assert repo.claim_next("w1") is not None
    assert repo.claim_next("w1") is not None
    assert repo.claim_next("w1") is None


# ---------- finish_attempt ----------


def claimed_job(session, worker_id="w1"):
    add_job(session)
    return JobRepository(session).claim_next(worker_id)


def test_finish_marks_the_job_succeeded_with_its_result(db_session):
    job = claimed_job(db_session)
    done = JobRepository(db_session).finish_attempt(
        job.id, worker_id="w1", attempt=1, new_status=JobStatus.SUCCEEDED, result={"ok": True}
    )
    assert done.status == JobStatus.SUCCEEDED
    assert done.result == {"ok": True}
    assert done.completed_at is not None
    assert done.error_message is None


def test_finish_records_the_error_when_failed(db_session):
    job = claimed_job(db_session)
    done = JobRepository(db_session).finish_attempt(
        job.id,
        worker_id="w1",
        attempt=1,
        new_status=JobStatus.FAILED,
        error_message="RuntimeError: boom",
    )
    assert done.status == JobStatus.FAILED
    assert done.error_message == "RuntimeError: boom"


def test_a_missing_result_is_stored_as_sql_null_not_json_null(db_session):
    job = claimed_job(db_session)
    JobRepository(db_session).finish_attempt(
        job.id, worker_id="w1", attempt=1, new_status=JobStatus.SUCCEEDED
    )
    is_null = db_session.execute(
        text("SELECT result IS NULL FROM jobs WHERE id = :id"), {"id": job.id}
    ).scalar_one()
    assert is_null is True


def test_finish_is_rejected_for_the_wrong_worker(db_session):
    job = claimed_job(db_session, "w1")
    result = JobRepository(db_session).finish_attempt(
        job.id, worker_id="intruder", attempt=1, new_status=JobStatus.SUCCEEDED
    )
    assert result is None
    db_session.refresh(job)
    assert job.status == JobStatus.RUNNING


def test_finish_is_rejected_for_a_stale_attempt_number(db_session):
    job = claimed_job(db_session)
    result = JobRepository(db_session).finish_attempt(
        job.id, worker_id="w1", attempt=99, new_status=JobStatus.SUCCEEDED
    )
    assert result is None


def test_finish_is_rejected_when_the_job_is_not_running(db_session):
    job = add_job(db_session)  # still QUEUED
    result = JobRepository(db_session).finish_attempt(
        job.id, worker_id="w1", attempt=0, new_status=JobStatus.SUCCEEDED
    )
    assert result is None