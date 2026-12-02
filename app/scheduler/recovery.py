import logging

from app.db import SessionLocal
from app.models import AttemptOutcome, JobStatus
from app.repositories.job_repository import JobRepository
from app.services.retry import RetryPolicy, decide_after_failure
from app.services.state_machine import assert_transition
from app.worker.heartbeat import SessionFactory

logger = logging.getLogger("taskforge.scheduler")


def recover_stale_jobs(
    session_factory: SessionFactory = SessionLocal,
    *,
    stale_after: float,
    policy: RetryPolicy,
    batch_size: int = 50,
) -> int:
    """Re-queue (or dead-letter) RUNNING jobs whose worker stopped heartbeating.

    A lost worker counts as a failed attempt: the job is retried with backoff while
    attempts remain, otherwise dead-lettered. Returns how many jobs were recovered.
    """
    recovered = 0
    with session_factory() as session:
        repo = JobRepository(session)
        for job in repo.find_stale_running(stale_after, batch_size):
            decision = decide_after_failure(
                attempt=job.attempts,
                max_attempts=job.max_attempts,
                permanent=False,
                policy=policy,
            )
            assert_transition(JobStatus.RUNNING, decision.status)
            error = f"worker lost: no heartbeat for over {stale_after:g}s (last worker: {job.locked_by})"
            # Fenced with the job's own lock token: we hold the row lock, so this succeeds,
            # and a late write from the dead worker will then be rejected.
            updated = repo.finish_attempt(
                job.id,
                worker_id=job.locked_by,
                attempt=job.attempts,
                new_status=decision.status,
                error_message=error,
                retry_delay=decision.retry_delay,
                outcome=AttemptOutcome.WORKER_LOST,
            )
            if updated is not None:
                recovered += 1
                logger.warning(
                    "job_recovered",
                    extra={
                        "job_id": str(job.id),
                        "tenant_id": str(job.tenant_id),
                        "lost_worker": job.locked_by,
                        "attempt": job.attempts,
                        "new_status": decision.status.value,
                    },
                )
        session.commit()
    return recovered