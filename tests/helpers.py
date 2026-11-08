import uuid

from sqlalchemy.orm import Session

from app.models import Job

TENANT_A = uuid.UUID("aaaaaaaa-aaaa-aaaa-aaaa-aaaaaaaaaaaa")
TENANT_B = uuid.UUID("bbbbbbbb-bbbb-bbbb-bbbb-bbbbbbbbbbbb")


def add_job(session: Session, tenant_id: uuid.UUID = TENANT_A, **overrides) -> Job:
    """Insert a job directly (bypassing the repository) so tests control every column."""
    values = {"tenant_id": tenant_id, "task_name": "send_email", "payload": {}}
    values.update(overrides)
    job = Job(**values)
    session.add(job)
    session.flush()
    return job