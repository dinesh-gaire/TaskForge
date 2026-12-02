from app.config import get_settings
from app.logging_config import configure_logging
from app.scheduler.runner import Scheduler


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    if settings.stale_job_after_seconds < 3 * settings.worker_heartbeat_interval_seconds:
        raise SystemExit(
            "STALE_JOB_AFTER_SECONDS must be at least 3x WORKER_HEARTBEAT_INTERVAL_SECONDS"
        )
    Scheduler(
        interval=settings.scheduler_interval_seconds,
        stale_after=settings.stale_job_after_seconds,
    ).run_forever()


if __name__ == "__main__":
    main()