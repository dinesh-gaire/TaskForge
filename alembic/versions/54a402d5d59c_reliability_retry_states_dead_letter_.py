"""reliability: retry states, dead letter, job_attempts

Revision ID: 54a402d5d59c
Revises: 8914e6772398
Create Date: 2026-12-12 09:19:42.983086

"""
from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op

# revision identifiers, used by Alembic.
revision: str = '54a402d5d59c'
down_revision: str | Sequence[str] | None = '8914e6772398'
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


OLD_STATUSES = ("QUEUED", "RUNNING", "SUCCEEDED", "FAILED", "CANCELLED")
NEW_STATUSES = (
    "QUEUED",
    "RETRY_SCHEDULED",
    "RUNNING",
    "SUCCEEDED",
    "FAILED",
    "DEAD_LETTER",
    "CANCELLED",
)
OUTCOMES = ("SUCCEEDED", "FAILED", "TIMED_OUT", "CANCELLED", "WORKER_LOST")


def _in_list(values: tuple[str, ...]) -> str:
    return ", ".join(f"'{v}'" for v in values)


def upgrade() -> None:
    op.drop_constraint(op.f("ck_jobs_status_valid"), "jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_jobs_status_valid"), "jobs", f"status IN ({_in_list(NEW_STATUSES)})"
    )

    op.drop_index("ix_jobs_due", table_name="jobs")
    op.create_index(
        "ix_jobs_due",
        "jobs",
        ["priority", "scheduled_at"],
        postgresql_where=sa.text("status IN ('QUEUED', 'RETRY_SCHEDULED')"),
    )
    op.create_index(
        "ix_jobs_running_heartbeat",
        "jobs",
        ["heartbeat_at"],
        postgresql_where=sa.text("status = 'RUNNING'"),
    )

    op.create_table(
        "job_attempts",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("job_id", sa.Uuid(), nullable=False),
        sa.Column("attempt_number", sa.SmallInteger(), nullable=False),
        sa.Column("worker_id", sa.String(length=100), nullable=False),
        sa.Column(
            "started_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False
        ),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(length=20), nullable=True),
        sa.Column("duration_ms", sa.Integer(), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.CheckConstraint(
            f"outcome IS NULL OR outcome IN ({_in_list(OUTCOMES)})",
            name=op.f("ck_job_attempts_outcome_valid"),
        ),
        sa.CheckConstraint(
            "(finished_at IS NULL) = (outcome IS NULL)",
            name=op.f("ck_job_attempts_finished_matches_outcome"),
        ),
        sa.ForeignKeyConstraint(
            ["job_id"], ["jobs.id"], name=op.f("fk_job_attempts_job_id_jobs"), ondelete="CASCADE"
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_job_attempts")),
    )
    op.create_index("ix_job_attempts_job_started", "job_attempts", ["job_id", "started_at"])
    op.create_index(
        "ux_job_attempts_one_open_per_job",
        "job_attempts",
        ["job_id"],
        unique=True,
        postgresql_where=sa.text("finished_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_table("job_attempts")
    op.drop_index("ix_jobs_running_heartbeat", table_name="jobs")
    op.drop_index("ix_jobs_due", table_name="jobs")

    # Map the new states onto the old ones so the old constraint can be restored.
    op.execute("UPDATE jobs SET status = 'QUEUED' WHERE status = 'RETRY_SCHEDULED'")
    op.execute("UPDATE jobs SET status = 'FAILED' WHERE status = 'DEAD_LETTER'")
    op.drop_constraint(op.f("ck_jobs_status_valid"), "jobs", type_="check")
    op.create_check_constraint(
        op.f("ck_jobs_status_valid"), "jobs", f"status IN ({_in_list(OLD_STATUSES)})"
    )
    op.create_index(
        "ix_jobs_due",
        "jobs",
        ["priority", "scheduled_at"],
        postgresql_where=sa.text("status = 'QUEUED'"),
    )
