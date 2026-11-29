import uuid

import pytest

from app.worker import tasks
from app.worker.registry import PermanentFailure, TaskCancelled, TaskContext, registry


@pytest.fixture(autouse=True)
def no_sleep(monkeypatch):
    monkeypatch.setattr(tasks.time, "sleep", lambda _seconds: None)


def make_ctx(job_id=None) -> TaskContext:
    return TaskContext(
        job_id=job_id or uuid.uuid4(),
        tenant_id=uuid.uuid4(),
        attempt=1,
        max_attempts=3,
        timeout_seconds=300,
        worker_id="test/0",
    )


def run(name, payload, job_id=None):
    return registry.get(name)(make_ctx(job_id), payload)


def test_all_demo_tasks_are_registered():
    assert set(registry.names()) >= {
        "echo",
        "send_email",
        "generate_pdf",
        "process_image",
        "send_notification",
        "process_dataset",
        "sleep",
        "always_fail",
    }


def test_echo_returns_the_payload():
    assert run("echo", {"a": 1}) == {"echo": {"a": 1}}


def test_send_email_is_deterministic_per_job():
    job_id = uuid.uuid4()
    first = run("send_email", {"to": "a@example.com"}, job_id)
    second = run("send_email", {"to": "a@example.com"}, job_id)
    other_job = run("send_email", {"to": "a@example.com"})
    assert first == second
    assert first["message_id"] != other_job["message_id"]


@pytest.mark.parametrize("payload", [{}, {"to": "nope"}, {"to": 5}])
def test_send_email_validates_the_recipient(payload):
    with pytest.raises(ValueError):
        run("send_email", payload)


def test_send_notification():
    assert run("send_notification", {"user_id": "u1", "message": "hi"})["delivered"] is True
    with pytest.raises(ValueError):
        run("send_notification", {"user_id": "u1"})


def test_always_fail_fails():
    with pytest.raises(RuntimeError, match="simulated failure"):
        run("always_fail", {})


def test_sleep_runs_and_is_capped():
    assert run("sleep", {"seconds": 0.01}) == {"slept": 0.01}
    with pytest.raises(ValueError):
        run("sleep", {"seconds": 61})
    with pytest.raises(ValueError):
        run("sleep", {"seconds": -1})


def test_sleep_stops_when_cancelled():
    ctx = make_ctx()
    ctx.cancel_event.set()
    with pytest.raises(TaskCancelled):
        registry.get("sleep")(ctx, {"seconds": 30})


def test_bad_payloads_are_permanent_failures():
    with pytest.raises(PermanentFailure):
        run("send_email", {})


def test_process_dataset_is_deterministic_and_validated():
    assert run("process_dataset", {"rows": 1000}) == run("process_dataset", {"rows": 1000})
    with pytest.raises(ValueError):
        run("process_dataset", {"rows": -1})


def test_process_image_fits_the_thumbnail_box():
    assert run("process_image", {"width": 4000, "height": 2000})["thumbnail"] == {
        "width": 128,
        "height": 64,
    }
    with pytest.raises(ValueError):
        run("process_image", {"width": 0, "height": 10})


def test_generate_pdf_validates_pages():
    assert run("generate_pdf", {"pages": 3})["pages"] == 3
    with pytest.raises(ValueError):
        run("generate_pdf", {"pages": 0})