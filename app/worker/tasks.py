import time
import uuid
from typing import Any

from app.worker.registry import InvalidPayloadError, TaskContext, registry


def _int_field(
    payload: dict[str, Any], key: str, *, minimum: int, maximum: int, default: int | None = None
) -> int:
    value = payload.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int) or not minimum <= value <= maximum:
        raise InvalidPayloadError(f"payload.{key} must be an integer between {minimum} and {maximum}")
    return value


@registry.register("echo")
def echo(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    return {"echo": payload}


@registry.register("send_email")
def send_email(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    to = payload.get("to")
    if not isinstance(to, str) or "@" not in to:
        raise InvalidPayloadError("payload.to must be an email address")
    time.sleep(0.2)  # simulated provider latency
    # A real provider dedupes on an idempotency key. Ours is derived from the job id, so
    # a duplicate execution yields the SAME message id instead of a second email.
    message_id = uuid.uuid5(uuid.NAMESPACE_URL, f"send_email:{ctx.job_id}")
    return {"message_id": str(message_id), "to": to}


@registry.register("generate_pdf")
def generate_pdf(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    pages = _int_field(payload, "pages", minimum=1, maximum=500, default=1)
    time.sleep(0.5)
    return {"pages": pages, "size_bytes": pages * 18_000}


@registry.register("process_image")
def process_image(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    width = _int_field(payload, "width", minimum=1, maximum=20_000)
    height = _int_field(payload, "height", minimum=1, maximum=20_000)
    scale = min(128 / width, 128 / height, 1)
    time.sleep(0.3)
    return {
        "thumbnail": {"width": max(1, round(width * scale)), "height": max(1, round(height * scale))}
    }


@registry.register("send_notification")
def send_notification(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    user_id = payload.get("user_id")
    message = payload.get("message")
    if not isinstance(user_id, str) or not user_id:
        raise InvalidPayloadError("payload.user_id is required")
    if not isinstance(message, str) or not message:
        raise InvalidPayloadError("payload.message is required")
    time.sleep(0.1)
    return {"delivered": True, "user_id": user_id}


@registry.register("process_dataset")
def process_dataset(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    rows = _int_field(payload, "rows", minimum=0, maximum=5_000_000, default=1000)
    checksum = sum(i * i for i in range(rows)) % 1_000_003
    return {"rows": rows, "checksum": checksum}


@registry.register("sleep")
def sleep(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    """Cooperative: wakes immediately and stops if the job is cancelled."""
    seconds = payload.get("seconds", 1)
    if isinstance(seconds, bool) or not isinstance(seconds, int | float) or not 0 <= seconds <= 60:
        raise InvalidPayloadError("payload.seconds must be a number between 0 and 60")
    if ctx.cancel_event.wait(timeout=seconds):
        ctx.raise_if_cancelled()
    return {"slept": seconds}


@registry.register("always_fail")
def always_fail(ctx: TaskContext, payload: dict[str, Any]) -> dict[str, Any]:
    raise RuntimeError("simulated failure")