# Progress
- [✅] M1 Step 0: scaffold, compose, config, db, /health
- [✅] M1 Step 1: schema + state machine design
- [✅] M1 Step 2: Pydantic schemas, the repository layer and the test database fixtures
- [✅] M1 Step 3: the service layer
- [✅] M1 Step 4: the API
- [✅] M1 Step 5: structured JSON logs with request IDs, concurrency
- [✅] M1 Step 6: a Dockerfile, the api service in Docker Compose (running migrations on start), a proper README, a coverage check

- [✅] M2 Step 0: design first: the claim query (FOR UPDATE SKIP LOCKED), the worker loop, the task registry and graceful shutdown
- [✅] M2 Step 1: the task registry and demo tasks (send email, generate PDF, simulated slow and failing tasks)
- [✅] M2 Step 2: claiming and finishing jobs in the repository and service, with the job_attempts table
- [✅] M2 Step 3: the worker process: polling loop, concurrency, SIGTERM handling
- [✅] M2 Step 4: multi-worker tests: 3 workers, 1,000 jobs, zero duplicates
- [✅] M2 Step 5: Docker Compose workers and docs

- [✅] M3 Step 0: retries with backoff
- [✅] M3 Step 1: dead-lettering and reprocessing
- [✅] M3 Step 2: per-attempt history
- [✅] M3 Step 3: heartbeats, crash recovery, and cooperative cancellation.
...