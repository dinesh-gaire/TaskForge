import json
import logging
import threading
import time
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import OperationalError

from app.config import get_settings
from app.db import SessionLocal
from app.models import Job, JobStatus
from app.repositories.job_repository import JobRepository
from app.services.retry import RetryPolicy, decide_after_failure
from app.services.state_machine import assert_transition
from app.worker.heartbeat import RunHandle, RunTracker, SessionFactory
from app.worker.registry import PermanentFailure, TaskCancelled, TaskContext, TaskRegistry

logger = logging.getLogger("taskforge.worker")

MAX_ERROR_LENGTH = 2000
FINISH_RETRIES = 3

SUCCESS = "success"
RETRYABLE = "retryable"
PERMANENT = "permanent"
CANCELLED = "cancelled"

EVENT_BY_STATUS = {
    JobStatus.SUCCEEDED: "job_succeeded",
    JobStatus.FAILED: "job_failed",
    JobStatus.RETRY_SCHEDULED: "job_retry_scheduled",
    JobStatus.DEAD_LETTER: "job_dead_lettered",
    JobStatus.CANCELLED: "job_cancelled",
}


@dataclass(frozen=True)
class Outcome:
    kind: str
    result: dict[str, Any] | None = None
    error: str | None = None


class TaskResultError(Exception):
    pass


def _validate_result(result: Any) -> dict[str, Any] | None:
    if result is None:
        return None
    if not isinstance(result, dict):
        raise TaskResultError("task result must be a JSON object (dict) or None")
    try:
        raw = json.dumps(result, allow_nan=False)
    except (TypeError, ValueError) as exc:
        raise TaskResultError(f"task result cannot be stored as JSON: {exc}") from exc
    if "\\u0000" in raw:
        raise TaskResultError("task result cannot be stored as JSON: contains NUL characters")
    if len(raw.encode()) > get_settings().max_result_bytes:
        raise TaskResultError("task result is too large")
    return result


def _format_error(exc: Exception) -> str:
    # Type and message only: never a traceback. Postgres text cannot hold NUL.
    return f"{type(exc).__name__}: {exc}".replace("\x00", "")[:MAX_ERROR_LENGTH]


def _execute(
    registry: TaskRegistry, job: Job, worker_id: str, cancel_event: threading.Event
) -> Outcome:
    func = registry.get(job.task_name)
    if func is None:
        # Retryable: during a rolling deploy an older worker may not know a new task yet.
        return Outcome(RETRYABLE, error=f"unknown task '{job.task_name}'")

    ctx = TaskContext(
        job_id=job.id,
        tenant_id=job.tenant_id,
        attempt=job.attempts,
        max_attempts=job.max_attempts,
        timeout_seconds=job.timeout_seconds,
        worker_id=worker_id,
        cancel_event=cancel_event,
    )
    log_extra = {"worker_id": worker_id, "job_id": str(job.id), "task_name": job.task_name}
    try:
        result = _validate_result(func(ctx, job.payload))
    except TaskCancelled:
        return Outcome(CANCELLED)
    except TaskResultError as exc:
        logger.warning("task_result_rejected", extra=log_extra)
        return Outcome(PERMANENT, error=_format_error(exc))
    except PermanentFailure as exc:
        logger.warning("task_permanent_failure", extra=log_extra)
        return Outcome(PERMANENT, error=_format_error(exc))
    except Exception as exc:  # a task may fail in any way; that must never kill the worker
        logger.error("task_exception", exc_info=exc, extra=log_extra)
        return Outcome(RETRYABLE, error=_format_error(exc))
    return Outcome(SUCCESS, result=result)


def _conclude(outcome: Outcome, job: Job, policy: RetryPolicy) -> tuple[JobStatus, float | None]:
    if outcome.kind == SUCCESS:
        return JobStatus.SUCCEEDED, None
    if outcome.kind == CANCELLED:
        return JobStatus.CANCELLED, None
    if outcome.kind == PERMANENT:
        return JobStatus.FAILED, None
    decision = decide_after_failure(
        attempt=job.attempts, max_attempts=job.max_attempts, permanent=False, policy=policy
    )
    return decision.status, decision.retry_delay


def _finish(
    session_factory: SessionFactory,
    job: Job,
    worker_id: str,
    status: JobStatus,
    outcome: Outcome,
    retry_delay: float | None,
    duration_ms: int,
) -> Job | None:
    """Record the outcome. A brief database blip must not lose a result that took
    minutes to compute, so retry a few times before giving up."""
    delay = 0.5
    for attempt in range(1, FINISH_RETRIES + 1):
        try:
            with session_factory() as session:
                finished = JobRepository(session).finish_attempt(
                    job.id,
                    worker_id=worker_id,
                    attempt=job.attempts,
                    new_status=status,
                    result=outcome.result,
                    error_message=outcome.error,
                    retry_delay=retry_delay,
                    duration_ms=duration_ms,
                )
                session.commit()
                return finished
        except OperationalError:
            if attempt == FINISH_RETRIES:
                raise
            logger.warning("job_finish_retry", extra={"job_id": str(job.id), "try": attempt})
            time.sleep(delay)
            delay *= 2
    return None  # unreachable


def run_one(
    registry: TaskRegistry,
    worker_id: str,
    session_factory: SessionFactory = SessionLocal,
    *,
    policy: RetryPolicy | None = None,
    tracker: RunTracker | None = None,
) -> bool:
    """Claim, execute and finish at most one job. Returns True if a job was processed."""
    policy = policy or RetryPolicy.from_settings()

    with session_factory() as session:
        job = JobRepository(session).claim_next(worker_id)
        session.commit()  # ends the transaction either way: no idle-in-transaction connections
    if job is None:
        return False

    handle = (
        tracker.begin(job.id, worker_id, job.attempts)
        if tracker
        else RunHandle(job.id, worker_id, job.attempts)
    )
    extra = {
        "worker_id": worker_id,
        "job_id": str(job.id),
        "tenant_id": str(job.tenant_id),
        "task_name": job.task_name,
        "attempt": job.attempts,
    }
    logger.info("job_claimed", extra=extra)

    started = time.perf_counter()
    try:
        outcome = _execute(registry, job, worker_id, handle.cancel_event)
    finally:
        if tracker:
            tracker.end(handle)
    duration_ms = int(round((time.perf_counter() - started) * 1000))

    status, retry_delay = _conclude(outcome, job, policy)
    assert_transition(JobStatus.RUNNING, status)

    finished = _finish(session_factory, job, worker_id, status, outcome, retry_delay, duration_ms)
    if finished is None:
        # The job was changed under us (lost lock). Never overwrite whoever owns it now.
        logger.warning("job_finish_rejected", extra={**extra, "duration_ms": duration_ms})
        return True

    result_extra = {**extra, "duration_ms": duration_ms}
    if retry_delay is not None:
        result_extra["retry_delay_seconds"] = round(retry_delay, 3)
    logger.info(EVENT_BY_STATUS[status], extra=result_extra)
    return True