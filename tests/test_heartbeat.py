from contextlib import nullcontext

from sqlalchemy import text

from app.repositories.job_repository import JobRepository
from app.worker.heartbeat import HeartbeatLoop, RunTracker
from tests.helpers import add_job


def make_running_job(session):
    add_job(session)
    return JobRepository(session).claim_next("w1/0")


def loop_for(session, tracker):
    return HeartbeatLoop(tracker, 5.0, lambda: nullcontext(session))


def test_a_beat_refreshes_the_heartbeat_of_running_jobs(db_session):
    job = make_running_job(db_session)
    db_session.execute(
        text("UPDATE jobs SET heartbeat_at = now() - interval '1 hour' WHERE id = :id"),
        {"id": job.id},
    )
    tracker = RunTracker()
    tracker.begin(job.id, "w1/0", job.attempts)

    loop_for(db_session, tracker).beat()

    db_session.refresh(job)
    assert job.heartbeat_at >= job.started_at  # was an hour in the past before the beat


def test_a_cancel_request_reaches_the_running_task(db_session):
    job = make_running_job(db_session)
    db_session.execute(text("UPDATE jobs SET cancel_requested = true WHERE id = :id"), {"id": job.id})
    tracker = RunTracker()
    handle = tracker.begin(job.id, "w1/0", job.attempts)

    loop_for(db_session, tracker).beat()

    assert handle.cancel_event.is_set()
    assert not handle.lost.is_set()


def test_a_lost_job_is_reported_to_the_task(db_session):
    job = make_running_job(db_session)
    db_session.execute(text("UPDATE jobs SET locked_by = 'other/0' WHERE id = :id"), {"id": job.id})
    tracker = RunTracker()
    handle = tracker.begin(job.id, "w1/0", job.attempts)

    loop_for(db_session, tracker).beat()

    assert handle.lost.is_set()
    assert handle.cancel_event.is_set()


def test_beating_with_nothing_running_does_not_touch_the_database():
    def explode():
        raise AssertionError("no database access expected")

    HeartbeatLoop(RunTracker(), 5.0, explode).beat()