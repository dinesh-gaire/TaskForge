import logging
import signal
import threading

from app.db import SessionLocal
from app.scheduler.recovery import recover_stale_jobs
from app.services.retry import RetryPolicy
from app.worker.heartbeat import SessionFactory

logger = logging.getLogger("taskforge.scheduler")


class Scheduler:
    """Periodic housekeeping. Every tick is safe to run from several processes at once."""

    def __init__(
        self,
        *,
        interval: float = 5.0,
        stale_after: float = 30.0,
        policy: RetryPolicy | None = None,
        session_factory: SessionFactory = SessionLocal,
    ) -> None:
        self.interval = interval
        self.stale_after = stale_after
        self.policy = policy or RetryPolicy.from_settings()
        self.session_factory = session_factory
        self._stop = threading.Event()
        self._signal_name: str | None = None

    def tick(self) -> int:
        """One round of housekeeping. Returns the number of jobs recovered."""
        return recover_stale_jobs(
            self.session_factory, stale_after=self.stale_after, policy=self.policy
        )

    def stop(self) -> None:
        self._stop.set()

    def run_forever(self) -> None:
        for sig in (signal.SIGTERM, signal.SIGINT):
            signal.signal(sig, self._handle_signal)
        logger.info(
            "scheduler_started",
            extra={"interval": self.interval, "stale_after": self.stale_after},
        )
        while not self._stop.is_set():
            try:
                self.tick()
            except Exception:
                logger.exception("scheduler_tick_failed")
            self._stop.wait(self.interval)
        logger.info("scheduler_stopped", extra={"signal": self._signal_name})

    def _handle_signal(self, signum: int, frame: object) -> None:
        self._signal_name = signal.Signals(signum).name
        self.stop()