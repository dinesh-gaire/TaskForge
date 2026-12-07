# Architecture decisions

## ADR-001: Postgres is both source of truth and the queue
Workers claim jobs with `SELECT ... FOR UPDATE SKIP LOCKED`. No Celery, no separate broker.
Redis is introduced only in Milestone 4 (rate limiting). Why: one source of truth, no
dual-write problem, fewer moving parts.

## ADR-002: Sync SQLAlchemy 2.0 with psycopg 3
Simpler to reason about and debug; workers are plain sync processes.

## ADR-003: Service layer owns transactions
Repositories never commit. Services decide transaction boundaries.

## ADR-004: Priority 1-10, lower number = more urgent
Keeps the worker "due jobs" index a plain ascending index.

## ADR-005: VARCHAR + CHECK instead of a native Postgres enum for status
Status set changes in Milestone 3; CHECK constraints are easy to alter, enum values are not.

## ADR-006: tenant_id has no FK until the tenants table exists (Milestone 4)

## ADR-007: Idempotent create via INSERT ... ON CONFLICT DO NOTHING, then SELECT
The unique constraint is the guarantee. Relies on READ COMMITTED (the default).

## ADR-008: Keyset pagination on (created_at, id), opaque base64 cursor
Stable under inserts and fast on large tables; offset pagination is not.

## ADR-009: Repository returns None from compare-and-set; service decides 404 vs 409

## ADR-010: Request hash defines "same request" for idempotency
SHA-256 of canonical JSON (task_name, payload, priority, max_attempts, timeout_seconds,
scheduled_at in UTC). Same key + same hash = retry (return original). Same key + different
hash = client error (409).

## ADR-011: Cancel is idempotent
Cancelling an already-cancelled job returns it. RUNNING/finished jobs return 409.
Cancelling running jobs is cooperative and arrives in Milestone 3.

## ADR-012: The state machine is the single source of truth for allowed moves
The service asks `sources_for(target)` instead of hard-coding which states can be cancelled.

## ADR-013: POST /jobs returns 201 (+Location) for new jobs, 200 for an idempotent replay

## ADR-014: One error shape {"error": {code, message, details?}}; validation errors never echo input

## ADR-015: X-Tenant-Id header is a TEMPORARY, unauthenticated stand-in
Replaced by hashed API keys in Milestone 4. Must not be deployed as-is.

## ADR-016: Structured JSON logs with stdlib logging; request id on every line
Valid inbound X-Request-ID is honored, otherwise generated. Returned in header and error bodies.

## ADR-017: Never log payloads, credentials, or query strings
Log identifiers (job_id, tenant_id, task_name) and request metadata only.

## ADR-018: Concurrency tests use real threads, real commits and TRUNCATE
They cannot use the rollback fixture, which would hide the races under test.

## ADR-019: Migrations run as a one-shot compose service, not at API startup
Avoids races between replicas; a failed migration blocks the API visibly.

## ADR-020: Compose profile "app" keeps `docker compose up -d` = database only
Preserves the local-uvicorn development workflow.

## ADR-021: Non-root slim image with a cached dependency layer and a healthcheck

## ADR-022: Claim with one atomic CTE: SELECT ... FOR UPDATE SKIP LOCKED, then UPDATE
Raw SQL on purpose: this statement is the heart of the system and should be readable.
The CTE is MATERIALIZED so the locking select runs exactly once.

## ADR-023: Finishing a job is fenced by (status=RUNNING, locked_by, attempts)
A slot that lost its claim can never overwrite the new owner's outcome.

## ADR-024: Threads per worker process, processes via --scale
Tasks are mostly I/O-bound. CPU-heavy tasks and hard timeouts move to subprocesses in M3.

## ADR-025: Unknown task names fail at execution, not at submission
The API stays decoupled from whatever tasks a worker deployment registers.

## ADR-026: job_attempts history table deferred to Milestone 3
Attempts are counted on the job row until retries make per-attempt history necessary.

## ADR-027: Idle workers poll with a jittered interval
Simple and robust. LISTEN/NOTIFY could cut idle latency later; not needed yet.

## ADR-028: FAILED = permanent (no retry); DEAD_LETTER = retries exhausted, reprocessable
Tasks raise PermanentFailure for input that can never work. Everything else is retryable.

## ADR-029: RETRY_SCHEDULED is a real, visible status; ix_jobs_due covers QUEUED + RETRY_SCHEDULED
Clients can see "waiting to retry". The claim predicate implies the partial index predicate.

## ADR-030: job_attempts history; a partial unique index allows one open attempt per job
The database itself enforces "at most one attempt in flight".

## ADR-031: One heartbeat thread per worker process; stale threshold must be >= 3x the interval
Avoids false recoveries from a single slow heartbeat.

## ADR-032: Recovery runs in a separate scheduler process using FOR UPDATE SKIP LOCKED
Any number of schedulers can run safely; recovery of a lost worker counts as a failed attempt.

## ADR-033: Cancelling a RUNNING job is a request (202), never a status change
Work already started cannot be un-done; a task that ignores the request ends SUCCEEDED.

## ADR-034: Unknown task names are retryable
During a rolling deploy an older worker may not yet know a new task.

## ADR-035: Reprocessing resets attempts to 0 and keeps the attempt history