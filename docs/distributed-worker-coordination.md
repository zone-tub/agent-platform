# Distributed worker coordination

## Current status

The database schema and repository primitives for execution leases are implemented in migration `0016_workflow_execution_leases`. They support exclusive acquisition, heartbeat renewal, expiry-based takeover, and release. The workflow service does not yet use these leases, so the runtime must still be operated as a single active API process per database.

## Intended ownership model

Each workflow execution has at most one active worker lease:

- `execution_id`: the workflow run being owned.
- `worker_id`: a process-unique identifier.
- `heartbeat_at`: the last successful renewal.
- `expires_at`: the point after which another worker may claim the execution.

A worker acquires the lease before scheduling execution and renews it periodically. A process that cannot renew its lease must stop executing the run. A new worker may take over only after the previous lease expires and the execution has been marked interrupted.

## Required integration work

1. Acquire a lease before a new run is queued or an interrupted run is resumed.
2. Renew the lease while a run is active, including while it waits for human approval.
3. Stop a worker when renewal proves that another worker owns the execution.
4. On startup, interrupt only queued/running/waiting executions whose lease is absent or expired.
5. Release leases on terminal completion, failure, or cancellation.
6. Make approval decisions durable and pollable across processes; an approval must never be lost because its in-memory future lives in another worker.
7. Add cross-process cancellation and event-stream delivery or explicitly require sticky routing for those operations.

## Safety limits

A lease is coordination, not an exactly-once guarantee. Tool invocation records and idempotency contracts remain the protection against uncertain external side effects. A worker that loses ownership must stop before starting additional side effects. The current lease primitives do not provide a fencing token to arbitrary external services.

Until the service heartbeat, approval polling, and cancellation/event behavior are integrated and tested, do not deploy multiple active API processes against the same database.
