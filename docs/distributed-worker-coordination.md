# Distributed worker coordination

## Current status

The database schema and repository primitives for execution leases are implemented in migration `0016_workflow_execution_leases`. The workflow service now acquires a lease before starting or resuming a run, renews it while active (including approval waits), and releases it on terminal completion. Startup recovery interrupts only executions whose lease is missing or expired. Tool starts, retries, checkpoints, events, and workflow state writes are checked against the owning lease. Approval decisions are persisted atomically and polled by the owning worker, so another API process can decide an approval without accessing the worker's in-memory future. Cancellation requests are persisted and observed by the owning worker's heartbeat. Event streams poll the durable event log, so subscribers on another API process receive live updates.

## Intended ownership model

Each workflow execution has at most one active worker lease:

- `execution_id`: the workflow run being owned.
- `worker_id`: a process-unique identifier.
- `heartbeat_at`: the last successful renewal.
- `expires_at`: the point after which another worker may claim the execution.

A worker acquires the lease before scheduling execution and renews it periodically. A process that cannot renew its lease must stop executing the run. A new worker may take over only after the previous lease expires and the execution has been marked interrupted.

## Remaining integration work

1. [Complete] Acquire a lease before a new run is queued or an interrupted run is resumed.
2. [Complete] Renew the lease while a run is active, including while it waits for human approval.
3. [Complete] Stop a worker when renewal proves that another worker owns the execution.
4. [Complete] On startup, interrupt only queued/running/waiting executions whose lease is absent or expired.
5. [Complete] Release leases on terminal completion, failure, or cancellation.
6. [Complete] Make approval decisions durable and pollable across processes.
7. [Complete] Persist cancellation requests and poll the durable event log for cross-process event streaming.
8. [In progress] Enforce one shared agent concurrency cap across all API processes with expiring database-backed slots.

## Safety limits

A lease is coordination, not an exactly-once guarantee. Tool invocation records and idempotency contracts remain the protection against uncertain external side effects. A worker that loses ownership must stop before starting additional side effects. The current lease primitives do not provide a fencing token to arbitrary external services.

Multiple API processes can share execution ownership, approval decisions, cancellation requests, and event streams through database-backed coordination. Migration `0018_workflow_agent_slots` adds a fixed-size shared slot pool for active agent calls; each process must configure the same `AGENT_PLATFORM_MAX_CONCURRENT_AGENTS` value. Slots are renewed while their execution lease is valid and expire after worker loss. Workflow-level concurrency limits remain enforced locally within the owning process. The lease is not a fencing token accepted by arbitrary external services, so tool idempotency and invocation-ledger safeguards remain necessary.
