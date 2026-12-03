import json
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.config import get_settings
from app.models.enums import AttemptOutcome, JobStatus

TASK_NAME_PATTERN = r"^[a-z][a-z0-9_.-]{0,99}$"
IDEMPOTENCY_KEY_PATTERN = r"^[A-Za-z0-9._:-]{1,255}$"
MAX_PAST_SKEW = timedelta(minutes=5)
MAX_FUTURE = timedelta(days=365)


class JobCreate(BaseModel):
    # extra="forbid": a client can never smuggle in fields like `status` or `attempts`.
    model_config = ConfigDict(extra="forbid")

    task_name: str = Field(pattern=TASK_NAME_PATTERN)
    payload: dict[str, Any] = Field(default_factory=dict)
    priority: int = Field(default=5, ge=1, le=10, description="1 = most urgent")
    max_attempts: int = Field(default=3, ge=1, le=20)
    timeout_seconds: int = Field(default=300, ge=1, le=86_400)
    scheduled_at: datetime | None = None
    idempotency_key: str | None = Field(default=None, pattern=IDEMPOTENCY_KEY_PATTERN)

    @field_validator("payload")
    @classmethod
    def payload_is_storable(cls, value: dict[str, Any]) -> dict[str, Any]:
        raw = json.dumps(value, separators=(",", ":"), allow_nan=False)
        if "\\u0000" in raw:
            raise ValueError("payload must not contain NUL characters")
        limit = get_settings().max_payload_bytes
        if len(raw.encode()) > limit:
            raise ValueError(f"payload exceeds {limit} bytes")
        return value

    @field_validator("scheduled_at")
    @classmethod
    def scheduled_at_is_sane(cls, value: datetime | None) -> datetime | None:
        if value is None:
            return value
        if value.tzinfo is None:
            raise ValueError("scheduled_at must include a timezone offset")
        now = datetime.now(UTC)
        if value < now - MAX_PAST_SKEW:
            raise ValueError("scheduled_at is in the past")
        if value > now + MAX_FUTURE:
            raise ValueError("scheduled_at is more than one year ahead")
        return value


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    task_name: str
    status: JobStatus
    payload: dict[str, Any]
    priority: int
    max_attempts: int
    attempts: int
    timeout_seconds: int
    scheduled_at: datetime
    started_at: datetime | None
    completed_at: datetime | None
    idempotency_key: str | None
    result: dict[str, Any] | None
    error_message: str | None
    cancel_requested: bool
    created_at: datetime
    updated_at: datetime


class JobListResponse(BaseModel):
    items: list[JobRead]
    next_cursor: str | None

class JobAttemptRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    attempt_number: int
    worker_id: str
    started_at: datetime
    finished_at: datetime | None
    outcome: AttemptOutcome | None
    duration_ms: int | None
    error_message: str | None


class JobAttemptListResponse(BaseModel):
    items: list[JobAttemptRead]