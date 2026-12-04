import threading
from concurrent.futures import ThreadPoolExecutor

from sqlalchemy import func, select

from app.db import SessionLocal
from app.models import Job, JobStatus
from app.repositories.job_repository import JobRepository
from app.schemas.job import JobCreate
from app.services.job_service import JobService
from tests.helpers import TENANT_A

THREADS = 20


def run_in_parallel(worker, n: int = THREADS) -> list:
    """Run worker(i) in n threads that all start at the same instant."""
    barrier = threading.Barrier(n)

    def wrapped(i: int):
        barrier.wait(timeout=10)
        return worker(i)

    with ThreadPoolExecutor(max_workers=n) as pool:
        return list(pool.map(wrapped, range(n)))


def count_jobs() -> int:
    with SessionLocal() as session:
        return session.scalar(select(func.count()).select_from(Job))


def insert_queued_job() -> object:
    with SessionLocal() as session:
        job = Job(tenant_id=TENANT_A, task_name="send_email")
        session.add(job)
        session.commit()
        return job.id


def test_concurrent_identical_submissions_create_exactly_one_job(clean_jobs):
    def submit(_):
        data = JobCreate(task_name="send_email", payload={"n": 1}, idempotency_key="order-1")
        with SessionLocal() as session:
            job, created = JobService(session).create_job(TENANT_A, data)
            return job.id, created

    results = run_in_parallel(submit)

    assert len({job_id for job_id, _ in results}) == 1
    assert sum(1 for _, created in results if created) == 1
    assert count_jobs() == 1


def test_concurrent_submissions_without_a_key_are_never_deduplicated(clean_jobs):
    def submit(_):
        with SessionLocal() as session:
            job, _ = JobService(session).create_job(
                TENANT_A, JobCreate(task_name="send_email", payload={"n": 1})
            )
            return job.id

    ids = run_in_parallel(submit)

    assert len(set(ids)) == THREADS
    assert count_jobs() == THREADS


def test_concurrent_cancels_all_succeed_and_leave_one_cancelled_job(clean_jobs):
    job_id = insert_queued_job()

    def cancel(_):
        with SessionLocal() as session:
            return JobService(session).cancel_job(TENANT_A, job_id).status

    statuses = run_in_parallel(cancel)

    assert set(statuses) == {"CANCELLED"}
    with SessionLocal() as session:
        assert session.get(Job, job_id).status == "CANCELLED"


def _cancel(job_id, barrier) -> str:
    barrier.wait(timeout=10)
    with SessionLocal() as session:
        return JobService(session).cancel_job(TENANT_A, job_id).status


def _claim(job_id, barrier) -> bool:
    """What a worker will do in Milestone 2: atomically move QUEUED -> RUNNING."""
    barrier.wait(timeout=10)
    with SessionLocal() as session:
        claimed = JobRepository(session).update_status_if(
            TENANT_A,
            job_id,
            expected=JobStatus.QUEUED,
            new=JobStatus.RUNNING,
            started_at=func.now(),
        )
        session.commit()
        return claimed is not None


def test_cancel_racing_a_worker_claim_has_exactly_one_winner(clean_jobs):
    for _ in range(40):
        job_id = insert_queued_job()
        barrier = threading.Barrier(2)

        with ThreadPoolExecutor(max_workers=2) as pool:
            cancel_future = pool.submit(_cancel, job_id, barrier)
            claim_future = pool.submit(_claim, job_id, barrier)
            cancel_status = cancel_future.result()
            claim_won = claim_future.result()

        with SessionLocal() as session:
            final = session.get(Job, job_id)

        if cancel_status == "CANCELLED":
            # Cancel won: the job never ran.
            assert not claim_won
            assert final.status == "CANCELLED"
            assert final.cancel_requested is False
        else:
            # The worker won: the job runs, and cancellation is only *requested*.
            assert claim_won
            assert cancel_status == "RUNNING"
            assert final.status == "RUNNING"
            assert final.cancel_requested is True