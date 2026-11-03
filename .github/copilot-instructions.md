# TaskForge conventions
- Python 3.13, FastAPI, SQLAlchemy 2.0 (sync, typed Mapped[] style), psycopg3, Alembic, pytest.
- Layers: api/ (routers) -> services/ (business rules) -> repositories/ (all SQL). Never put SQL in routers.
- Every query on tenant data MUST filter by tenant_id.
- Job status changes go through the state machine in app/services/state_machine.py only.
- Use atomic compare-and-set UPDATEs (WHERE status = ...) instead of read-then-write.
- Never log credentials or full job payloads. Use structured JSON logs with request_id.
- Every new feature needs tests; tests run against real Postgres, not mocks.
- Keep functions small and typed. Run `ruff check` and `pytest` before finishing.