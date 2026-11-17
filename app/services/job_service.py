import logging
import uuid
from dataclasses import dataclass

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.models import Job, JobStatus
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
from app.services.state_machine import sources_for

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

    def cancel_job(self, tenant_id: uuid.UUID, job_id: uuid.UUID) -> Job:
        """Cancel a job that has not started. Cancelling an already-cancelled job succeeds."""
        # One atomic UPDATE ... WHERE status IN (...). No read-then-write race window.
        cancelled = self.jobs.update_status_if(
            tenant_id,
            job_id,
            expected=sources_for(JobStatus.CANCELLED),
            new=JobStatus.CANCELLED,
            completed_at=func.now(),
        )
        if cancelled is not None:
            self.session.commit()
            logger.info(
                "job_cancelled", extra={"job_id": str(job_id), "tenant_id": str(tenant_id)}
            )
            return cancelled

        # The update matched nothing: find out why, to answer 404 vs 200 vs 409.
        current = self.jobs.get(tenant_id, job_id)
        if current is None:
            raise JobNotFoundError(job_id)
        if current.status == JobStatus.CANCELLED:
            return current
        raise JobStateConflictError(job_id, current.status, JobStatus.CANCELLED)