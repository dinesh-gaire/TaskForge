from contextlib import nullcontext

from sqlalchemy import text

from app.models import JobStatus
from app.repositories.job_repository import JobRepository
from app.scheduler.recovery import recover_stale_jobs
from app.scheduler.runner import Scheduler
from app.services.retry import RetryPolicy
from tests.helpers import add_job, attempts_for

FAST = RetryPolicy(base_delay=0.1, factor=2.0, max_delay=1.0, jitter_ratio=0.0)


def make_running_job(session, *, attempts=1, max_attempts=3, heartbeat_age="1 hour"):
    add_job(session, attempts=attempts - 1, max_attempts=max_attempts)
    job = JobRepository(session).claim_next("dead/0")
    session.execute(
        text(f"UPDATE jobs SET heartbeat_at = now() - interval '{heartbeat_age}' WHERE id = :id"),
        {"id": job.id},
    )
    return job


def recover(session, stale_after=30.0):
    return recover_stale_jobs(lambda: nullcontext(session), stale_after=stale_after, policy=FAST)


def test_a_stale_job_with_attempts_left_is_scheduled_for_a_retry(db_session):
    job = make_running_job(db_session, attempts=1, max_attempts=3)
    assert recover(db_session) == 1
    db_session.refresh(job)
    assert job.status == JobStatus.RETRY_SCHEDULED
    assert "worker lost" in job.error_message
    assert job.completed_at is None

    [attempt] = attempts_for(db_session, job.id)
    assert attempt.outcome == "WORKER_LOST"
    assert attempt.finished_at is not None


def test_a_stale_job_with_no_attempts_left_is_dead_lettered(db_session):
    job = make_running_job(db_session, attempts=3, max_attempts=3)
    assert recover(db_session) == 1
    db_session.refresh(job)
    assert job.status == JobStatus.DEAD_LETTER


def test_a_job_with_a_fresh_heartbeat_is_left_alone(db_session):
    job = make_running_job(db_session, heartbeat_age="1 second")
    assert recover(db_session) == 0
    db_session.refresh(job)
    assert job.status == JobStatus.RUNNING


def test_jobs_that_are_not_running_are_ignored(db_session):
    add_job(db_session)  # QUEUED
    assert recover(db_session) == 0


def test_every_stale_job_in_a_batch_is_recovered(db_session):
    for _ in range(3):
        make_running_job(db_session)
    assert recover(db_session) == 3


def test_the_dead_workers_late_write_is_rejected_after_recovery(db_session):
    job = make_running_job(db_session)
    recover(db_session)
    late = JobRepository(db_session).finish_attempt(
        job.id, worker_id="dead/0", attempt=1, new_status=JobStatus.SUCCEEDED, result={"late": True}
    )
    assert late is None
    db_session.refresh(job)
    assert job.status == JobStatus.RETRY_SCHEDULED


def test_the_scheduler_tick_runs_recovery(db_session):
    make_running_job(db_session)
    scheduler = Scheduler(
        interval=1.0,
        stale_after=30.0,
        policy=FAST,
        session_factory=lambda: nullcontext(db_session),
    )
    assert scheduler.tick() == 1