from datetime import UTC, datetime, timedelta, timezone

import pytest

from app.schemas.job import JobCreate
from app.services.hashing import compute_request_hash


def body(**overrides) -> JobCreate:
    data = {"task_name": "send_email", "payload": {"a": 1, "b": 2}}
    data.update(overrides)
    return JobCreate(**data)


def test_hash_is_stable_sha256_hex():
    h = compute_request_hash(body())
    assert h == compute_request_hash(body())
    assert len(h) == 64


def test_payload_key_order_does_not_matter():
    assert compute_request_hash(body(payload={"a": 1, "b": 2})) == compute_request_hash(
        body(payload={"b": 2, "a": 1})
    )


def test_idempotency_key_is_not_part_of_the_hash():
    assert compute_request_hash(body(idempotency_key="k1")) == compute_request_hash(
        body(idempotency_key="k2")
    )


@pytest.mark.parametrize(
    "change",
    [
        {"task_name": "generate_pdf"},
        {"payload": {"a": 1, "b": 3}},
        {"priority": 1},
        {"max_attempts": 5},
        {"timeout_seconds": 60},
    ],
)
def test_changing_a_meaningful_field_changes_the_hash(change):
    assert compute_request_hash(body()) != compute_request_hash(body(**change))


def test_same_instant_in_different_offsets_hashes_equal():
    instant = datetime.now(UTC) + timedelta(hours=1)
    nepal = instant.astimezone(timezone(timedelta(hours=5, minutes=45)))
    assert compute_request_hash(body(scheduled_at=instant)) == compute_request_hash(
        body(scheduled_at=nepal)
    )