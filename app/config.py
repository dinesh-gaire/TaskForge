from functools import lru_cache

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    app_name: str = "TaskForge"
    environment: str = "development"
    log_level: str = "INFO"
    database_url: str = "postgresql+psycopg://taskforge:taskforge@localhost:5432/taskforge"
    db_pool_size: int = 10
    db_max_overflow: int = 5
    max_payload_bytes: int = 65_536

    worker_concurrency: int = 4
    worker_poll_interval_seconds: float = 1.0
    worker_shutdown_grace_seconds: float = 30.0
    max_result_bytes: int = 262_144

    retry_base_delay_seconds: float = 5.0
    retry_factor: float = 2.0
    retry_max_delay_seconds: float = 3600.0
    retry_jitter_ratio: float = 0.2
    worker_heartbeat_interval_seconds: float = 5.0
    stale_job_after_seconds: float = 30.0
    scheduler_interval_seconds: float = 5.0


@lru_cache
def get_settings() -> Settings:
    return Settings()