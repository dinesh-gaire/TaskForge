import hashlib
import json
from datetime import UTC

from app.schemas.job import JobCreate


def compute_request_hash(data: JobCreate) -> str:
    """Fingerprint of a create-job request, used to tell a client retry
    (same key, same request) from key reuse (same key, different request)."""
    scheduled = data.scheduled_at.astimezone(UTC).isoformat() if data.scheduled_at else None
    canonical = {
        "task_name": data.task_name,
        "payload": data.payload,
        "priority": data.priority,
        "max_attempts": data.max_attempts,
        "timeout_seconds": data.timeout_seconds,
        "scheduled_at": scheduled,
    }
    raw = json.dumps(
        canonical,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()