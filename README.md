# TaskForge

A multi-tenant background job platform for Python applications, built from scratch with
FastAPI and PostgreSQL. Clients submit jobs over a REST API; independent workers (Milestone 2)
will claim and execute them, with retries, dead-lettering and crash recovery (Milestone 3).

> **Status:** Milestone 1 complete (job management API). Workers, reliability, security and
> AWS deployment are in progress. See [Roadmap](#roadmap).

## Why this exists

Slow work (emails, PDFs, image processing) should not block an HTTP request, and it must
survive failures: crashed workers, duplicate deliveries, retries. TaskForge uses PostgreSQL
as both the source of truth and the queue (`SELECT ... FOR UPDATE SKIP LOCKED`), so there is
a single place where a job's state lives and no dual-write problem between a database and a
broker.

## Architecture (Milestone 1)

```
 client ──HTTP──▶  FastAPI  ──▶  service layer  ──▶  repository  ──▶  PostgreSQL
                  (routers)    (rules, state       (all SQL)          (jobs table,
                                machine, commits)                      constraints)
```

- **Routers** validate input and map domain errors to HTTP.
- **Services** hold business rules (state machine, idempotency) and own transactions.
- **Repositories** contain all SQL, including atomic compare-and-set updates.
- **PostgreSQL** enforces invariants itself (CHECK constraints, unique idempotency key).

## Quick start

```bash
docker compose --profile app up --build -d
curl localhost:8000/health
open http://localhost:8000/docs
```

Local development (API on your machine, Postgres in Docker):

```bash
python -m venv .venv && source .venv/bin/activate
pip install -e ".[dev]"
cp .env.example .env
docker compose up -d                 # database only
alembic upgrade head
uvicorn app.main:app --reload
pytest                               # needs the database running
```

## API

All job endpoints require an `X-Tenant-Id: <uuid>` header.
**This is a temporary stand-in for authentication and is replaced by API keys in Milestone 4.**

| Method | Path | Description |
|---|---|---|
| POST | `/api/v1/jobs` | Create a job. `201` new, `200` idempotent replay |
| GET | `/api/v1/jobs` | List jobs, newest first. Filters, keyset pagination |
| GET | `/api/v1/jobs/{id}` | Get one job |
| POST | `/api/v1/jobs/{id}/cancel` | Cancel a job that has not started |

```bash
T=11111111-1111-1111-1111-111111111111
curl -X POST localhost:8000/api/v1/jobs \
  -H "X-Tenant-Id: $T" -H "Content-Type: application/json" \
  -d '{"task_name":"send_email","payload":{"to":"sita@example.com"},"idempotency_key":"order-8841"}'
```

Errors always look like `{"error": {"code": "...", "message": "...", "request_id": "..."}}`.
Every response carries an `X-Request-ID` header that also appears on every log line.

## Guarantees and how they are tested

| Guarantee | Mechanism | Test |
|---|---|---|
| Same idempotency key never creates two jobs, even under 20 simultaneous requests | `UNIQUE (tenant_id, idempotency_key)` + `INSERT ... ON CONFLICT DO NOTHING` | `tests/test_concurrency.py` |
| Same key with a different request is rejected, not silently ignored | SHA-256 request hash | `tests/test_job_service.py` |
| A job is never both cancelled and started | Atomic `UPDATE ... WHERE status IN (...)` | cancel-vs-claim race test, 40 rounds |
| Invalid status changes are impossible | State machine + database CHECK constraints | `tests/test_state_machine.py` |
| Tenants cannot see each other's jobs | Every query filters by `tenant_id` | repository, service and API tests |
| Pagination is stable and fast | Keyset pagination on `(created_at, id)` | `tests/test_job_repository.py` |

Run the suite with `pytest` (add `--cov` for coverage). Tests run against a real PostgreSQL
database, not mocks, because the properties above only exist in a real database.

## Design decisions

See [`docs/decisions.md`](docs/decisions.md). Highlights: Postgres as the queue, sync
SQLAlchemy 2.0, services own transactions, VARCHAR + CHECK instead of a native enum,
lower priority number = more urgent.

## Project layout

```
app/
  api/            routers, dependencies, error handlers
  models/         SQLAlchemy models and enums
  schemas/        Pydantic request/response models
  repositories/   all SQL
  services/       business rules, state machine, hashing
  middleware.py   request id + request logging
alembic/          migrations
tests/            unit, repository, API and concurrency tests
```

## Roadmap

- [x] **Milestone 1:** job API, schema, state machine, idempotency, tests, Docker
- [ ] **Milestone 2:** independent workers claiming jobs with `SKIP LOCKED`
- [ ] **Milestone 3:** retries with backoff, dead-letter queue, crash recovery, scheduling
- [ ] **Milestone 4:** API keys, multi-tenancy hardening, rate limits, Prometheus and Grafana
- [ ] **Milestone 5:** AWS deployment with Terraform and CI/CD