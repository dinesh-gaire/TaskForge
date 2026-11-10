import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import func, select

from app.models import Job, JobStatus
from app.repositories.job_repository import JobFilters, JobRepository, NewJob
from tests.helpers import TENANT_A, TENANT_B, add_job

BASE = datetime(2026, 1, 1, tzinfo=UTC)


def new_job(tenant_id=TENANT_A, **overrides) -> NewJob:
    values = {
        "tenant_id": tenant_id,
        "task_name": "send_email",
        "payload": {"to": "a@example.com"},
        "priority": 5,
        "max_attempts": 3,
        "timeout_seconds": 300,
        "scheduled_at": None,
        "idempotency_key": None,
        "request_hash": None,
    }
    values.update(overrides)
    return NewJob(**values)


# ---------- create_or_get ----------


def test_create_returns_job_with_defaults(db_session):
    job, created = JobRepository(db_session).create_or_get(new_job())
    assert created is True
    assert isinstance(job.id, uuid.UUID)
    assert job.status == JobStatus.QUEUED
    assert job.attempts == 0
    assert job.created_at is not None
    assert job.scheduled_at is not None


def test_same_idempotency_key_returns_existing_job(db_session):
    repo = JobRepository(db_session)
    first, created_first = repo.create_or_get(new_job(idempotency_key="k1"))
    second, created_second = repo.create_or_get(new_job(idempotency_key="k1"))

    assert (created_first, created_second) == (True, False)
    assert first.id == second.id
    assert db_session.scalar(select(func.count()).select_from(Job)) == 1


def test_same_key_in_different_tenants_creates_two_jobs(db_session):
    repo = JobRepository(db_session)
    a, _ = repo.create_or_get(new_job(TENANT_A, idempotency_key="k1"))
    b, created = repo.create_or_get(new_job(TENANT_B, idempotency_key="k1"))
    assert created is True
    assert a.id != b.id


def test_jobs_without_a_key_never_collide(db_session):
    repo = JobRepository(db_session)
    a, created_a = repo.create_or_get(new_job())
    b, created_b = repo.create_or_get(new_job())
    assert created_a and created_b
    assert a.id != b.id


# ---------- get ----------


def test_get_is_tenant_scoped(db_session):
    job = add_job(db_session, TENANT_A)
    repo = JobRepository(db_session)
    assert repo.get(TENANT_A, job.id).id == job.id
    assert repo.get(TENANT_B, job.id) is None
    assert repo.get(TENANT_A, uuid.uuid4()) is None


# ---------- list ----------


def test_list_is_newest_first_and_tenant_scoped(db_session):
    old = add_job(db_session, created_at=BASE)
    new = add_job(db_session, created_at=BASE + timedelta(hours=1))
    add_job(db_session, TENANT_B, created_at=BASE + timedelta(hours=2))

    page = JobRepository(db_session).list_jobs(TENANT_A)
    assert [j.id for j in page.items] == [new.id, old.id]
    assert page.next_cursor is None


def test_list_filters(db_session):
    email = add_job(db_session, task_name="send_email", status="QUEUED", created_at=BASE)
    pdf = add_job(
        db_session,
        task_name="generate_pdf",
        status="SUCCEEDED",
        created_at=BASE + timedelta(hours=1),
    )
    repo = JobRepository(db_session)

    by_status = repo.list_jobs(TENANT_A, JobFilters(status=JobStatus.SUCCEEDED))
    assert [j.id for j in by_status.items] == [pdf.id]

    by_task = repo.list_jobs(TENANT_A, JobFilters(task_name="send_email"))
    assert [j.id for j in by_task.items] == [email.id]

    # created_from is inclusive, created_to is exclusive
    window = repo.list_jobs(
        TENANT_A,
        JobFilters(created_from=BASE, created_to=BASE + timedelta(hours=1)),
    )
    assert [j.id for j in window.items] == [email.id]


def test_keyset_pagination_visits_every_job_exactly_once(db_session):
    expected = [add_job(db_session, created_at=BASE + timedelta(minutes=i)).id for i in range(25)]
    repo = JobRepository(db_session)

    seen, cursor = [], None
    while True:
        page = repo.list_jobs(TENANT_A, limit=10, cursor=cursor)
        seen.extend(j.id for j in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert seen == list(reversed(expected))


def test_pagination_handles_identical_timestamps(db_session):
    for _ in range(5):
        add_job(db_session, created_at=BASE)  # same created_at: id is the tie-breaker
    repo = JobRepository(db_session)

    seen, cursor = [], None
    while True:
        page = repo.list_jobs(TENANT_A, limit=2, cursor=cursor)
        seen.extend(j.id for j in page.items)
        if page.next_cursor is None:
            break
        cursor = page.next_cursor

    assert len(seen) == 5
    assert len(set(seen)) == 5


# ---------- update_status_if ----------


def test_update_status_if_changes_status_when_expected_matches(db_session):
    job = add_job(db_session)
    updated = JobRepository(db_session).update_status_if(
        TENANT_A, job.id, expected=JobStatus.QUEUED, new=JobStatus.CANCELLED
    )
    assert updated is not None
    assert updated.status == JobStatus.CANCELLED


def test_update_status_if_does_nothing_when_state_differs(db_session):
    job = add_job(db_session, status="RUNNING")
    result = JobRepository(db_session).update_status_if(
        TENANT_A, job.id, expected=JobStatus.QUEUED, new=JobStatus.CANCELLED
    )
    assert result is None
    db_session.refresh(job)
    assert job.status == JobStatus.RUNNING


def test_update_status_if_is_tenant_scoped(db_session):
    job = add_job(db_session, TENANT_A)
    result = JobRepository(db_session).update_status_if(
        TENANT_B, job.id, expected=JobStatus.QUEUED, new=JobStatus.CANCELLED
    )
    assert result is None
    db_session.refresh(job)
    assert job.status == JobStatus.QUEUED

def test_update_status_if_accepts_several_expected_states(db_session):
    job = add_job(db_session, status="RUNNING")
    updated = JobRepository(db_session).update_status_if(
        TENANT_A,
        job.id,
        expected={JobStatus.QUEUED, JobStatus.RUNNING},
        new=JobStatus.FAILED,
    )
    assert updated is not None
    assert updated.status == JobStatus.FAILED