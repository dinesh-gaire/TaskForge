import logging
import os
import random
import signal
import socket
import threading
import time

from app.db import SessionLocal
from app.services.retry import RetryPolicy
from app.worker.executor import SessionFactory, run_one
from app.worker.heartbeat import HeartbeatLoop, RunTracker
from app.worker.registry import TaskRegistry

logger = logging.getLogger("taskforge.worker")


class Worker:
    """N slots (threads) that each loop: claim -> execute -> finish,
    plus one heartbeat thread that keeps running jobs alive."""

    def __init__(
        self,
        registry: TaskRegistry,
        *,
        concurrency: int = 4,
        poll_interval: float = 1.0,
        shutdown_grace: float = 30.0,
        heartbeat_interval: float = 5.0,
        retry_policy: RetryPolicy | None = None,
        worker_id: str | None = None,
        session_factory: SessionFactory = SessionLocal,
    ) -> None:
        if concurrency < 1:
            raise ValueError("concurrency must be at least 1")
        self.registry = registry
        self.concurrency = concurrency
        self.poll_interval = poll_interval
        self.shutdown_grace = shutdown_grace
        self.retry_policy = retry_policy or RetryPolicy.from_settings()
        self.worker_id = worker_id or f"{socket.gethostname()}-{os.getpid()}"
        self.session_factory = session_factory
        self.tracker = RunTracker()
        self._heartbeat = HeartbeatLoop(self.tracker, heartbeat_interval, session_factory)
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._signal_name: str | None = None

    def start(self) -> None:
        if self._threads:
            raise RuntimeError("worker already started")
        self._heartbeat.start()
        for index in range(self.concurrency):
            thread = threading.Thread(
                target=self._slot_loop,
                args=(f"{self.worker_id}/{index}",),
                name=f"slot-{index}",
                daemon=True,
            )
            thread.start()
            self._threads.append(thread)
        logger.info(
            "worker_started",
            extra={
                "worker_id": self.worker_id,
                "concurrency": self.concurrency,
                "tasks": self.registry.names(),
            },
        )

    def stop(self) -> None:
        """Stop claiming new jobs. Jobs already running are allowed to finish
        (and keep heartbeating until they do)."""
        self._stop.set()

    def join(self, timeout: float | None = None) -> bool:
        """Wait for all slots to exit. Returns True if they all did."""
        deadline = None if timeout is None else time.monotonic() + timeout
        for thread in self._threads:
            remaining = None if deadline is None else max(0.0, deadline - time.monotonic())
            thread.join(remaining)
        all_done = not any(thread.is_alive() for thread in self._threads)
        if all_done:
            self._heartbeat.stop()
            if self._heartbeat.is_alive():
                self._heartbeat.join(2.0)
        return all_done

    def run_forever(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self._handle_signal)
        self.start()
        while not self._stop.wait(0.5):
            if not any(thread.is_alive() for thread in self._threads):
                logger.error("worker_all_slots_died", extra={"worker_id": self.worker_id})
                break

        logger.info(
            "worker_stopping",
            extra={"worker_id": self.worker_id, "signal": self._signal_name},
        )
        if self.join(self.shutdown_grace):
            logger.info("worker_stopped", extra={"worker_id": self.worker_id})
        else:
            logger.error(
                "worker_shutdown_grace_exceeded",
                extra={"worker_id": self.worker_id, "grace_seconds": self.shutdown_grace},
            )

    def _handle_signal(self, signum: int, frame: object) -> None:
        # Only set a flag here: logging inside a signal handler can deadlock.
        self._signal_name = signal.Signals(signum).name
        self.stop()

    def _slot_loop(self, slot_id: str) -> None:
        consecutive_errors = 0
        while not self._stop.is_set():
            try:
                processed = run_one(
                    self.registry,
                    slot_id,
                    self.session_factory,
                    policy=self.retry_policy,
                    tracker=self.tracker,
                )
                consecutive_errors = 0
            except Exception:
                consecutive_errors += 1
                logger.exception(
                    "worker_slot_error",
                    extra={"slot_id": slot_id, "consecutive_errors": consecutive_errors},
                )
                self._stop.wait(min(30.0, 2.0**consecutive_errors))
                continue
            if not processed:
                # Idle: poll again after a jittered delay so slots don't stampede together.
                self._stop.wait(self.poll_interval * random.uniform(0.8, 1.2))
        logger.info("worker_slot_stopped", extra={"slot_id": slot_id})