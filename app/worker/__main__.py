import app.worker.tasks  # noqa: F401  (importing registers the demo tasks)
from app.config import get_settings
from app.logging_config import configure_logging
from app.worker.registry import registry
from app.worker.runner import Worker


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)

    capacity = settings.db_pool_size + settings.db_max_overflow
    if settings.worker_concurrency > capacity:
        raise SystemExit(
            f"WORKER_CONCURRENCY ({settings.worker_concurrency}) exceeds the database "
            f"pool capacity ({capacity}); raise DB_POOL_SIZE or lower the concurrency"
        )
    if settings.stale_job_after_seconds < 3 * settings.worker_heartbeat_interval_seconds:
        raise SystemExit(
            "STALE_JOB_AFTER_SECONDS must be at least 3x WORKER_HEARTBEAT_INTERVAL_SECONDS, "
            "otherwise a single slow heartbeat gets a healthy job recovered"
        )

    Worker(
        registry,
        concurrency=settings.worker_concurrency,
        poll_interval=settings.worker_poll_interval_seconds,
        shutdown_grace=settings.worker_shutdown_grace_seconds,
        heartbeat_interval=settings.worker_heartbeat_interval_seconds,
    ).run_forever()


if __name__ == "__main__":
    main()