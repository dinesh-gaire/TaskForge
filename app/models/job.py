import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import (
    Boolean,
    CheckConstraint,
    DateTime,
    Index,
    Integer,
    SmallInteger,
    String,
    Text,
    UniqueConstraint,
    func,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.orm import Mapped, mapped_column

from app.db import Base
from app.models.enums import JobStatus

_STATUS_LIST = ", ".join(f"'{s.value}'" for s in JobStatus)


class Job(Base):
    __tablename__ = "jobs"

    id: Mapped[uuid.UUID] = mapped_column(primary_key=True, default=uuid.uuid4)
    tenant_id: Mapped[uuid.UUID] = mapped_column(nullable=False)

    task_name: Mapped[str] = mapped_column(String(100), nullable=False)
    payload: Mapped[dict[str, Any]] = mapped_column(
        JSONB, nullable=False, server_default=text("'{}'::jsonb")
    )

    status: Mapped[str] = mapped_column(
        String(20),
        nullable=False,
        default=JobStatus.QUEUED.value,
        server_default=JobStatus.QUEUED.value,
    )
    priority: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="5")
    max_attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="3")
    attempts: Mapped[int] = mapped_column(SmallInteger, nullable=False, server_default="0")
    timeout_seconds: Mapped[int] = mapped_column(Integer, nullable=False, server_default="300")

    scheduled_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    completed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))

    idempotency_key: Mapped[str | None] = mapped_column(String(255))
    request_hash: Mapped[str | None] = mapped_column(String(64))

    result: Mapped[dict[str, Any] | None] = mapped_column(JSONB)
    error_message: Mapped[str | None] = mapped_column(Text)

    # Used by workers in Milestones 2-3.
    locked_by: Mapped[str | None] = mapped_column(String(100))
    heartbeat_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    cancel_requested: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default=text("false")
    )

    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    __table_args__ = (
        CheckConstraint(f"status IN ({_STATUS_LIST})", name="status_valid"),
        CheckConstraint("priority BETWEEN 1 AND 10", name="priority_range"),
        CheckConstraint("max_attempts BETWEEN 1 AND 20", name="max_attempts_range"),
        CheckConstraint("attempts >= 0", name="attempts_non_negative"),
        CheckConstraint("attempts <= max_attempts", name="attempts_within_max"),
        CheckConstraint("timeout_seconds BETWEEN 1 AND 86400", name="timeout_range"),
        UniqueConstraint("tenant_id", "idempotency_key", name="uq_jobs_tenant_idempotency_key"),
        # Listing: WHERE tenant_id = ? ORDER BY created_at DESC, id DESC (backward scan).
        Index("ix_jobs_tenant_created", "tenant_id", "created_at", "id"),
        # Worker claim query: only claimable rows are indexed, ordered by urgency then age.
        Index(
            "ix_jobs_due",
            "priority",
            "scheduled_at",
            postgresql_where=text("status IN ('QUEUED', 'RETRY_SCHEDULED')"),
        ),
        # Recovery query: RUNNING jobs ordered by how stale their heartbeat is.
        Index(
            "ix_jobs_running_heartbeat",
            "heartbeat_at",
            postgresql_where=text("status = 'RUNNING'"),
        ),
    )