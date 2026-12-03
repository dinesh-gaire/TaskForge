import uuid
from datetime import datetime
from typing import Annotated

from fastapi import APIRouter, Query, Response

from app.api.deps import Service, TenantId
from app.models import Job, JobStatus
from app.repositories.job_repository import JobFilters
from app.schemas.errors import ErrorResponse
from app.schemas.job import (
    JobAttemptListResponse,
    JobAttemptRead,
    JobCreate,
    JobListResponse,
    JobRead,
)
from app.services.errors import InvalidInputError
from app.services.job_service import DEFAULT_PAGE_SIZE, MAX_PAGE_SIZE

router = APIRouter(
    prefix="/jobs",
    tags=["jobs"],
    responses={
        401: {"model": ErrorResponse, "description": "Missing or invalid tenant header"},
        422: {"model": ErrorResponse, "description": "Validation error"},
    },
)


def _require_aware(name: str, value: datetime | None) -> None:
    if value is not None and value.tzinfo is None:
        raise InvalidInputError(
            f"{name} must include a timezone offset (e.g. 2026-01-01T00:00:00Z)"
        )


@router.post(
    "",
    response_model=JobRead,
    status_code=201,
    summary="Create a job",
    responses={
        200: {"model": JobRead, "description": "Idempotent replay: the original job"},
        409: {"model": ErrorResponse, "description": "Idempotency key reused with a different request"},
    },
)
def create_job(body: JobCreate, response: Response, tenant_id: TenantId, service: Service) -> Job:
    job, created = service.create_job(tenant_id, body)
    response.headers["Location"] = f"/api/v1/jobs/{job.id}"
    if not created:
        response.status_code = 200
    return job


@router.get("", response_model=JobListResponse, summary="List jobs (newest first)")
def list_jobs(
    tenant_id: TenantId,
    service: Service,
    status: Annotated[JobStatus | None, Query()] = None,
    task_name: Annotated[str | None, Query(max_length=100)] = None,
    created_from: Annotated[
        datetime | None, Query(description="Inclusive. Must include a timezone, e.g. ...Z")
    ] = None,
    created_to: Annotated[
        datetime | None, Query(description="Exclusive. Must include a timezone, e.g. ...Z")
    ] = None,
    limit: Annotated[int, Query(ge=1, le=MAX_PAGE_SIZE)] = DEFAULT_PAGE_SIZE,
    cursor: Annotated[str | None, Query(max_length=512)] = None,
) -> JobListResponse:
    _require_aware("created_from", created_from)
    _require_aware("created_to", created_to)
    if created_from and created_to and created_from >= created_to:
        raise InvalidInputError("created_from must be earlier than created_to")

    result = service.list_jobs(
        tenant_id,
        JobFilters(
            status=status,
            task_name=task_name,
            created_from=created_from,
            created_to=created_to,
        ),
        limit=limit,
        cursor=cursor,
    )
    return JobListResponse(
        items=[JobRead.model_validate(job) for job in result.items],
        next_cursor=result.next_cursor,
    )


@router.get(
    "/{job_id}",
    response_model=JobRead,
    summary="Get a job",
    responses={404: {"model": ErrorResponse, "description": "Job not found"}},
)
def get_job(job_id: uuid.UUID, tenant_id: TenantId, service: Service) -> Job:
    return service.get_job(tenant_id, job_id)


@router.post(
    "/{job_id}/cancel",
    response_model=JobRead,
    summary="Cancel a job",
    description=(
        "QUEUED and RETRY_SCHEDULED jobs are cancelled immediately (200). A RUNNING job is "
        "only asked to stop (202, status stays RUNNING with cancel_requested=true): the task "
        "must cooperate, and a task that finishes anyway ends SUCCEEDED."
    ),
    responses={
        202: {"model": JobRead, "description": "Cancellation requested for a running job"},
        404: {"model": ErrorResponse, "description": "Job not found"},
        409: {"model": ErrorResponse, "description": "Job already finished"},
    },
)
def cancel_job(
    job_id: uuid.UUID, response: Response, tenant_id: TenantId, service: Service
) -> Job:
    job = service.cancel_job(tenant_id, job_id)
    if job.status == JobStatus.RUNNING:
        response.status_code = 202
    return job


@router.post(
    "/{job_id}/reprocess",
    response_model=JobRead,
    summary="Re-queue a dead-lettered job with a fresh set of attempts",
    responses={
        404: {"model": ErrorResponse, "description": "Job not found"},
        409: {"model": ErrorResponse, "description": "Job is not dead-lettered"},
    },
)
def reprocess_job(job_id: uuid.UUID, tenant_id: TenantId, service: Service) -> Job:
    return service.reprocess_job(tenant_id, job_id)


@router.get(
    "/{job_id}/attempts",
    response_model=JobAttemptListResponse,
    summary="Execution history of a job",
    responses={404: {"model": ErrorResponse, "description": "Job not found"}},
)
def list_attempts(
    job_id: uuid.UUID, tenant_id: TenantId, service: Service
) -> JobAttemptListResponse:
    attempts = service.list_attempts(tenant_id, job_id)
    return JobAttemptListResponse(items=[JobAttemptRead.model_validate(a) for a in attempts])