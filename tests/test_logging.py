import json
import logging

from app.logging_config import JsonFormatter
from app.schemas.job import JobCreate
from app.services.job_service import JobService
from tests.helpers import TENANT_A


def test_json_formatter_includes_extras_request_id_and_exceptions():
    try:
        raise ValueError("boom")
    except ValueError:
        import sys

        exc_info = sys.exc_info()

    record = logging.LogRecord(
        "taskforge.test", logging.ERROR, __file__, 1, "something_happened", (), exc_info
    )
    record.job_id = "abc"
    record.request_id = "req-12345678"

    output = json.loads(JsonFormatter().format(record))
    assert output["event"] == "something_happened"
    assert output["level"] == "ERROR"
    assert output["logger"] == "taskforge.test"
    assert output["job_id"] == "abc"
    assert output["request_id"] == "req-12345678"
    assert output["timestamp"].endswith("+00:00")
    assert "ValueError: boom" in output["exception"]


def test_job_events_are_logged_without_payload_contents(db_session, caplog):
    caplog.set_level(logging.INFO)
    service = JobService(db_session)
    data = JobCreate(
        task_name="send_email",
        payload={"to": "private-person@example.com"},
        idempotency_key="k1",
    )

    job, _ = service.create_job(TENANT_A, data)
    service.create_job(TENANT_A, data)
    service.cancel_job(TENANT_A, job.id)

    records = [r for r in caplog.records if r.name == "taskforge.jobs"]
    assert [r.getMessage() for r in records] == [
        "job_created",
        "job_create_replayed",
        "job_cancelled",
    ]
    assert records[0].job_id == str(job.id)
    assert records[0].tenant_id == str(TENANT_A)
    assert records[0].task_name == "send_email"
    for record in records:
        assert "private-person@example.com" not in str(record.__dict__)