import uuid
from typing import Annotated

from fastapi import Depends, Header
from sqlalchemy.orm import Session

from app.db import get_db
from app.services.errors import AuthenticationError
from app.services.job_service import JobService


def get_tenant_id(
    x_tenant_id: Annotated[
        str | None,
        Header(description="TEMPORARY stand-in for API-key auth (replaced in Milestone 4)."),
    ] = None,
) -> uuid.UUID:
    if not x_tenant_id:
        raise AuthenticationError("Missing X-Tenant-Id header")
    try:
        return uuid.UUID(x_tenant_id)
    except ValueError as exc:
        raise AuthenticationError("X-Tenant-Id must be a valid UUID") from exc


def get_job_service(db: Annotated[Session, Depends(get_db)]) -> JobService:
    return JobService(db)


TenantId = Annotated[uuid.UUID, Depends(get_tenant_id)]
Service = Annotated[JobService, Depends(get_job_service)]