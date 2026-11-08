import uuid
from datetime import UTC, datetime

import pytest

from app.pagination import InvalidCursorError, decode_cursor, encode_cursor


def test_roundtrip_preserves_microseconds():
    created = datetime(2026, 5, 1, 12, 30, 45, 123456, tzinfo=UTC)
    job_id = uuid.uuid4()
    assert decode_cursor(encode_cursor(created, job_id)) == (created, job_id)


@pytest.mark.parametrize("token", ["", "garbage", "e30", "bm90LWpzb24"])
def test_garbage_cursors_are_rejected(token):
    with pytest.raises(InvalidCursorError):
        decode_cursor(token)