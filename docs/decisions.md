# Architecture decisions

## ADR-001: Postgres is both source of truth and the queue
Workers claim jobs with `SELECT ... FOR UPDATE SKIP LOCKED`. No Celery, no separate broker.
Redis is introduced only in Milestone 4 (rate limiting). Why: one source of truth, no
dual-write problem, fewer moving parts.

## ADR-002: Sync SQLAlchemy 2.0 with psycopg 3
Simpler to reason about and debug; workers are plain sync processes.

## ADR-003: Service layer owns transactions
Repositories never commit. Services decide transaction boundaries.