import os
from pathlib import Path
from fastapi.testclient import TestClient

from app.db import get_db
from app.main import app

TEST_DATABASE_URL = os.environ.get(
    "TEST_DATABASE_URL",
    "postgresql+psycopg://taskforge:taskforge@localhost:5432/taskforge_test",
)
# Must happen BEFORE app modules are imported: the app engine reads DATABASE_URL at import.
os.environ["DATABASE_URL"] = TEST_DATABASE_URL

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.db import engine

ROOT = Path(__file__).resolve().parent.parent

# Safety guard: never run destructive test setup against a non-test database.
if not (make_url(TEST_DATABASE_URL).database or "").endswith("_test"):
    raise RuntimeError("TEST_DATABASE_URL must point to a database whose name ends in _test")


def _alembic_config() -> Config:
    cfg = Config(str(ROOT / "alembic.ini"))
    cfg.set_main_option("script_location", str(ROOT / "alembic"))
    return cfg


@pytest.fixture(scope="session")
def migrated_database():
    """Build the schema from migrations (tests downgrade and upgrade paths too)."""
    cfg = _alembic_config()
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
    yield


@pytest.fixture
def db_session(migrated_database):
    """A session wrapped in an outer transaction that is rolled back after each test.

    session.commit() inside the code under test only releases a SAVEPOINT, so tests
    can exercise real commit paths and still leave the database clean.
    """
    connection = engine.connect()
    outer = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        autoflush=False,
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        outer.rollback()
        connection.close()

@pytest.fixture
def client(db_session):
    """API client whose requests run inside the rolled-back test transaction."""

    def override_get_db():
        yield db_session

    app.dependency_overrides[get_db] = override_get_db
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.clear()

@pytest.fixture
def clean_jobs(migrated_database):
    """For tests that need REAL commits across several connections.

    Safe because conftest refuses to run against a database not ending in _test.
    """

    def truncate() -> None:
        with engine.begin() as connection:
            connection.execute(text("TRUNCATE TABLE job_attempts, jobs"))

    truncate()
    yield
    truncate()