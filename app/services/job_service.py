import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import func, null
from sqlalchemy.orm import Session

from app.models import Job, JobAttempt, JobStatus
from app.pagination import InvalidCursorError, decode_cursor, encode_cursor
from app.repositories.job_repository import JobFilters, JobRepository, NewJob
from app.schemas.job import JobCreate
from app.services.errors import (
    IdempotencyConflictError,
    InvalidInputError,
    JobNotFoundError,
    JobStateConflictError,
)
from app.services.hashing import compute_request_hash
from app.services.state_machine import assert_transition, immediately_cancellable

logger = logging.getLogger("taskforge.jobs")

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 200


@dataclass(frozen=True)
class JobListResult:
    items: list[Job]
    next_cursor: str | None


class JobService:
    """Business rules for jobs. Owns the transaction boundary: it commits,
    the repository never does."""

    def __init__(self, session: Session, repository: JobRepository | None = None) -> None:
        self.session = session
        self.jobs = repository or JobRepository(session)

    def create_job(self, tenant_id: uuid.UUID, data: JobCreate) -> tuple[Job, bool]:
        """Create a job. Returns (job, created).

        With an idempotency key, a repeat of the same request returns the original
        job (created=False). The same key with a different request is a client error.
        """
        request_hash = compute_request_hash(data)
        job, created = self.jobs.create_or_get(
            NewJob(
                tenant_id=tenant_id,
                task_name=data.task_name,
                payload=data.payload,
                priority=data.priority,
                max_attempts=data.max_attempts,
                timeout_seconds=data.timeout_seconds,
                scheduled_at=data.scheduled_at,
                idempotency_key=data.idempotency_key,
                request_hash=request_hash,
            )
        )
        context = {"job_id": str(job.id), "tenant_id": str(tenant_id), "task_name": job.task_name}
        if not created and job.request_hash != request_hash:
            self.session.rollback()
            logger.warning("idempotency_conflict", extra=context)
            raise IdempotencyConflictError()

        self.session.commit()
        logger.info("job_created" if created else "job_create_replayed", extra=context)
        return job, created

    def get_job(self, tenant_id: uuid.UUID, job_id: uuid.UUID) -> Job:
        job = self.jobs.get(tenant_id, job_id)
        if job is None:
            raise JobNotFoundError(job_id)
        return job

    def list_jobs(
        self,
        tenant_id: uuid.UUID,
        filters: JobFilters | None = None,
        *,
        limit: int = DEFAULT_PAGE_SIZE,
        cursor: str | None = None,
    ) -> JobListResult:
        limit = min(max(limit, 1), MAX_PAGE_SIZE)
        decoded = None
        if cursor is not None:
            try:
                decoded = decode_cursor(cursor)
            except InvalidCursorError as exc:
                raise InvalidInputError("The pagination cursor is invalid") from exc

        page = self.jobs.list_jobs(tenant_id, filters, limit=limit, cursor=decoded)
        next_cursor = encode_cursor(*page.next_cursor) if page.next_cursor else None
        return JobListResult(items=page.items, next_cursor=next_cursor)

    def list_attempts(self, tenant_id: uuid.UUID, job_id: uuid.UUID) -> list[JobAttempt]:
        self.get_job(tenant_id, job_id)  # 404 for unknown or foreign jobs
        return self.jobs.list_attempts(tenant_id, job_id)

    def cancel_job(self, tenant_id: uuid.UUID, job_id: uuid.UUID) -> Job:
        """Cancel a job.

        - QUEUED / RETRY_SCHEDULED: cancelled immediately.
        - RUNNING: cancellation is only *requested*. The returned job is still RUNNING
          with cancel_requested=True; its task must cooperate. We never claim to have
          undone work that already started.
        - CANCELLED: returned as is (cancelling is idempotent).
        - anything else: conflict.
        """
        context = {"job_id": str(job_id), "tenant_id": str(tenant_id)}
        current = None
        # A job can change state between our attempts (e.g. RUNNING -> RETRY_SCHEDULED),
        # so retry a few times before giving up.
        for _ in range(3):
            cancelled = self.jobs.update_status_if(
                tenant_id,
                job_id,
                expected=immediately_cancellable(),
                new=JobStatus.CANCELLED,
                completed_at=func.now(),
            )
            if cancelled is not None:
                self.session.commit()
                logger.info("job_cancelled", extra=context)
                return cancelled

            requested = self.jobs.request_cancel(tenant_id, job_id)
            if requested is not None:
                self.session.commit()
                logger.info("job_cancel_requested", extra=context)
                return requested

            current = self.jobs.get(tenant_id, job_id)
            if current is None:
                raise JobNotFoundError(job_id)
            if current.status == JobStatus.CANCELLED:
                return current
            if current.status not in immediately_cancellable() | {JobStatus.RUNNING}:
                break
        raise JobStateConflictError(job_id, current.status, JobStatus.CANCELLED)

    def reprocess_job(self, tenant_id: uuid.UUID, job_id: uuid.UUID) -> Job:
        """Give a dead-lettered job a fresh set of attempts. The attempt history is kept."""
        assert_transition(JobStatus.DEAD_LETTER, JobStatus.QUEUED)
        job = self.jobs.update_status_if(
            tenant_id,
            job_id,
            expected=JobStatus.DEAD_LETTER,
            new=JobStatus.QUEUED,
            attempts=0,
            scheduled_at=func.now(),
            started_at=None,
            completed_at=None,
            locked_by=None,
            heartbeat_at=None,
            cancel_requested=False,
            error_message=None,
            result=null(),
        )
        if job is not None:
            self.session.commit()
            logger.info("job_reprocessed", extra={"job_id": str(job_id), "tenant_id": str(tenant_id)})
            return job

        current = self.jobs.get(tenant_id, job_id)
        if current is None:
            raise JobNotFoundError(job_id)
        raise JobStateConflictError(job_id, current.status, JobStatus.QUEUED)