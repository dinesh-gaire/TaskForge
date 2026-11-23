import uuid
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import func, null, select, text, tuple_, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.models import Job, JobStatus

IDEMPOTENCY_CONSTRAINT = "uq_jobs_tenant_idempotency_key"
CLAIM_SQL = text(
    """
    WITH next_job AS MATERIALIZED (
        SELECT id
        FROM jobs
        WHERE status = 'QUEUED'
          AND scheduled_at <= now()
          AND attempts < max_attempts
        ORDER BY priority, scheduled_at
        LIMIT 1
        FOR UPDATE SKIP LOCKED
    )
    UPDATE jobs
    SET status = 'RUNNING',
        attempts = jobs.attempts + 1,
        locked_by = :worker_id,
        started_at = now(),
        heartbeat_at = now(),
        updated_at = now()
    FROM next_job
    WHERE jobs.id = next_job.id
    RETURNING jobs.*
    """
)


@dataclass(frozen=True)
class NewJob:
    tenant_id: uuid.UUID
    task_name: str
    payload: dict[str, Any]
    priority: int
    max_attempts: int
    timeout_seconds: int
    scheduled_at: datetime | None
    idempotency_key: str | None
    request_hash: str | None


@dataclass(frozen=True)
class JobFilters:
    status: JobStatus | None = None
    task_name: str | None = None
    created_from: datetime | None = None  # inclusive
    created_to: datetime | None = None  # exclusive


@dataclass(frozen=True)
class JobPage:
    items: list[Job]
    next_cursor: tuple[datetime, uuid.UUID] | None


class JobRepository:
    """All SQL for jobs. Never commits and never enforces business rules:
    the service layer owns transactions and the state machine."""

    def __init__(self, session: Session) -> None:
        self.session = session

    def create_or_get(self, new: NewJob) -> tuple[Job, bool]:
        """Insert a job, or return the existing one for the same (tenant, idempotency key).

        Returns (job, created). INSERT ... ON CONFLICT DO NOTHING is atomic: if a
        concurrent transaction holds the same key, Postgres waits for it to finish
        and then skips our insert, so exactly one row can ever exist. This relies on
        the default READ COMMITTED isolation: the follow-up SELECT sees that row.
        """
        stmt = (
            pg_insert(Job)
            .values(
                id=uuid.uuid4(),
                tenant_id=new.tenant_id,
                task_name=new.task_name,
                payload=new.payload,
                priority=new.priority,
                max_attempts=new.max_attempts,
                timeout_seconds=new.timeout_seconds,
                scheduled_at=new.scheduled_at if new.scheduled_at is not None else func.now(),
                idempotency_key=new.idempotency_key,
                request_hash=new.request_hash,
            )
            .on_conflict_do_nothing(constraint=IDEMPOTENCY_CONSTRAINT)
            .returning(Job)
        )
        job = self.session.execute(stmt).scalar_one_or_none()
        if job is not None:
            return job, True

        existing = self.session.execute(
            select(Job).where(
                Job.tenant_id == new.tenant_id,
                Job.idempotency_key == new.idempotency_key,
            )
        ).scalar_one()
        return existing, False

    def get(self, tenant_id: uuid.UUID, job_id: uuid.UUID) -> Job | None:
        return self.session.execute(
            select(Job).where(Job.id == job_id, Job.tenant_id == tenant_id)
        ).scalar_one_or_none()

    def list_jobs(
        self,
        tenant_id: uuid.UUID,
        filters: JobFilters | None = None,
        *,
        limit: int = 50,
        cursor: tuple[datetime, uuid.UUID] | None = None,
    ) -> JobPage:
        """Keyset pagination, newest first, ordered by (created_at, id)."""
        filters = filters or JobFilters()
        stmt = select(Job).where(Job.tenant_id == tenant_id)
        if filters.status is not None:
            stmt = stmt.where(Job.status == filters.status.value)
        if filters.task_name is not None:
            stmt = stmt.where(Job.task_name == filters.task_name)
        if filters.created_from is not None:
            stmt = stmt.where(Job.created_at >= filters.created_from)
        if filters.created_to is not None:
            stmt = stmt.where(Job.created_at < filters.created_to)
        if cursor is not None:
            stmt = stmt.where(tuple_(Job.created_at, Job.id) < tuple_(*cursor))

        stmt = stmt.order_by(Job.created_at.desc(), Job.id.desc()).limit(limit + 1)
        rows = list(self.session.execute(stmt).scalars())

        items = rows[:limit]
        next_cursor = (items[-1].created_at, items[-1].id) if len(rows) > limit else None
        return JobPage(items=items, next_cursor=next_cursor)

    def update_status_if(
        self,
        tenant_id: uuid.UUID,
        job_id: uuid.UUID,
        *,
        expected: JobStatus | Collection[JobStatus],
        new: JobStatus,
        **fields: Any,
    ) -> Job | None:
        """Atomic compare-and-set: change status only if it is currently one of `expected`.

        Returns the updated job, or None if the job doesn't exist for this tenant OR
        was not in an expected state (the caller decides which: 404 vs 409).
        """
        expected_values = (
            [expected.value]
            if isinstance(expected, JobStatus)
            else [status.value for status in expected]
        )
        stmt = (
            update(Job)
            .where(
                Job.id == job_id,
                Job.tenant_id == tenant_id,
                Job.status.in_(expected_values),
            )
            .values(status=new.value, updated_at=func.now(), **fields)
            .returning(Job)
        )
        return self.session.execute(
            stmt,
            execution_options={"populate_existing": True, "synchronize_session": False},
        ).scalar_one_or_none()

    def claim_next(self, worker_id: str) -> Job | None:
        """Atomically claim the most urgent due job, or return None.

        SKIP LOCKED makes concurrent workers pass over rows another worker has locked
        instead of waiting, so no job is claimed twice and nobody blocks.
        """
        stmt = select(Job).from_statement(CLAIM_SQL.bindparams(worker_id=worker_id))
        return self.session.execute(
            stmt, execution_options={"populate_existing": True}
        ).scalar_one_or_none()

    def finish_attempt(
        self,
        job_id: uuid.UUID,
        *,
        worker_id: str,
        attempt: int,
        new_status: JobStatus,
        result: dict[str, Any] | None = None,
        error_message: str | None = None,
    ) -> Job | None:
        """Fenced compare-and-set: only the slot that holds the job, on the attempt it
        claimed, may finish it. Returns None if the job moved on (lost lock)."""
        stmt = (
            update(Job)
            .where(
                Job.id == job_id,
                Job.status == JobStatus.RUNNING.value,
                Job.locked_by == worker_id,
                Job.attempts == attempt,
            )
            .values(
                status=new_status.value,
                # null() stores SQL NULL; a bare None would be stored as JSON 'null'.
                result=result if result is not None else null(),
                error_message=error_message,
                completed_at=func.now(),
                updated_at=func.now(),
            )
            .returning(Job)
        )
        return self.session.execute(
            stmt,
            execution_options={"populate_existing": True, "synchronize_session": False},
        ).scalar_one_or_none()