from datetime import UTC, datetime, timedelta

import pytest
from pydantic import ValidationError

from app.schemas.job import JobCreate


def test_defaults():
    job = JobCreate(task_name="send_email")
    assert (job.priority, job.max_attempts, job.timeout_seconds) == (5, 3, 300)
    assert job.payload == {}
    assert job.scheduled_at is None


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("task_name", "Send Email"),
        ("task_name", ""),
        ("task_name", "1abc"),
        ("priority", 0),
        ("priority", 11),
        ("max_attempts", 0),
        ("max_attempts", 21),
        ("timeout_seconds", 0),
        ("timeout_seconds", 86_401),
        ("idempotency_key", "has space"),
        ("idempotency_key", ""),
    ],
)
def test_rejects_invalid_values(field, value):
    with pytest.raises(ValidationError):
        JobCreate(**{"task_name": "send_email", field: value})


def test_rejects_unknown_fields_such_as_status():
    with pytest.raises(ValidationError):
        JobCreate(task_name="send_email", status="SUCCEEDED")


def test_rejects_oversized_payload():
    with pytest.raises(ValidationError):
        JobCreate(task_name="send_email", payload={"blob": "a" * 70_000})


def test_rejects_nan_in_payload():
    with pytest.raises(ValidationError):
        JobCreate(task_name="send_email", payload={"x": float("nan")})


def test_scheduled_at_rules():
    now = datetime.now(UTC)
    with pytest.raises(ValidationError):
        JobCreate(task_name="send_email", scheduled_at=datetime.now())  # naive
    with pytest.raises(ValidationError):
        JobCreate(task_name="send_email", scheduled_at=now - timedelta(hours=1))
    with pytest.raises(ValidationError):
        JobCreate(task_name="send_email", scheduled_at=now + timedelta(days=400))
    JobCreate(task_name="send_email", scheduled_at=now - timedelta(minutes=1))  # clock skew ok
    JobCreate(task_name="send_email", scheduled_at=now + timedelta(hours=1))

def test_rejects_nul_characters_in_payload():
    with pytest.raises(ValidationError):
        JobCreate(task_name="send_email", payload={"x": "bad\u0000value"})