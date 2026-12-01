import logging
import threading
import uuid
from collections.abc import Callable
from contextlib import AbstractContextManager
from dataclasses import dataclass, field

from sqlalchemy.orm import Session

from app.repositories.job_repository import JobRepository

logger = logging.getLogger("taskforge.worker")

SessionFactory = Callable[[], AbstractContextManager[Session]]


@dataclass
class RunHandle:
    """One job currently executing in this process."""

    job_id: uuid.UUID
    slot_id: str
    attempt: int
    cancel_event: threading.Event = field(default_factory=threading.Event)
    lost: threading.Event = field(default_factory=threading.Event)


class RunTracker:
    """Thread-safe registry of the jobs this process is running right now."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._running: dict[uuid.UUID, RunHandle] = {}

    def begin(self, job_id: uuid.UUID, slot_id: str, attempt: int) -> RunHandle:
        handle = RunHandle(job_id=job_id, slot_id=slot_id, attempt=attempt)
        with self._lock:
            self._running[job_id] = handle
        return handle

    def end(self, handle: RunHandle) -> None:
        with self._lock:
            self._running.pop(handle.job_id, None)

    def snapshot(self) -> list[RunHandle]:
        with self._lock:
            return list(self._running.values())


class HeartbeatLoop(threading.Thread):
    """Periodically proves this process's running jobs are alive, and relays
    cancellation requests to them. A process that cannot reach the database stops
    heartbeating, so its jobs become stale and get recovered: correct behaviour."""

    def __init__(self, tracker: RunTracker, interval: float, session_factory: SessionFactory) -> None:
        super().__init__(name="heartbeat", daemon=True)
        self.tracker = tracker
        self.interval = interval
        self.session_factory = session_factory
        self._halt = threading.Event()

    def run(self) -> None:
        while not self._halt.wait(self.interval):
            self.beat()

    def stop(self) -> None:
        self._halt.set()

    def beat(self) -> None:
        handles = self.tracker.snapshot()
        if not handles:
            return
        try:
            with self.session_factory() as session:
                repo = JobRepository(session)
                states = [
                    (handle, repo.heartbeat(handle.job_id, worker_id=handle.slot_id, attempt=handle.attempt))
                    for handle in handles
                ]
                session.commit()
        except Exception:
            logger.exception("heartbeat_failed")
            return

        for handle, cancel_requested in states:
            if cancel_requested is None:
                # We no longer own this job (recovered elsewhere). Tell the task to stop;
                # its eventual finish will be rejected by the fence anyway.
                if not handle.lost.is_set():
                    logger.warning(
                        "job_lock_lost", extra={"job_id": str(handle.job_id), "slot_id": handle.slot_id}
                    )
                handle.lost.set()
                handle.cancel_event.set()
            elif cancel_requested:
                handle.cancel_event.set()