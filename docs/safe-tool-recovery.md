# Safe tool-call recovery design

## Status

The durable invocation ledger, explicit idempotency contracts, append-only per-agent transcript persistence, approval-to-invocation identity linkage, transcript replay, crash-boundary tests, and strict resume preflight are implemented. The owner-scoped resume endpoint can recover tool-calling agents only when their transcript and invocation history pass the eligibility checks below. Recovery currently supports one saved transcript attempt per tool agent. Durable worker leases and cross-process approval polling support multiple API processes sharing a database; cancellation requests and live event streams are coordinated through durable database polling.

## Problem

An agent can receive a tool call from the model, execute the handler, and then lose the process before the agent result is checkpointed. On restart, rerunning the agent can execute the same external action again. A database transaction cannot atomically commit with an arbitrary external service, so the platform must not claim exactly-once execution by itself.

Human approval introduces a related boundary: an approval can be granted before the tool runs, while the process can fail before or after the external action. A saved approval decision alone is not proof that the action completed.

## Required invariants

1. Never infer that a tool ran successfully merely because it was approved.
2. Never rerun an uncertain side effect unless the tool has an explicit idempotency contract and receives the same stable idempotency key.
3. Never return a previously stored tool result for a different tool name or different arguments.
4. If the model produces a different call sequence during replay, fail closed rather than matching calls by position alone.
5. Resume tool-calling workflows only when every persisted tool call can be reconciled safely; ambiguous or unsafe calls must remain interrupted.
6. A tool that does not support idempotency remains non-resumable if its invocation outcome is uncertain.
7. Do not describe this as exactly-once execution. The platform can provide deduplicated retries only when the external tool handler and its downstream service honor the idempotency key.

## Proposed persisted invocation record

Add a `workflow_tool_invocations` table with a stable invocation ID and these fields:

- `execution_id`, `agent_id`, and a monotonically increasing `call_index` scoped to the agent execution.
- `tool_name` and a canonical JSON argument fingerprint (plus arguments where retention policy permits).
- `status`: `prepared`, `running`, `succeeded`, or `failed`.
- `idempotency_key`, nullable for tools that do not support idempotency.
- `approval_id`, nullable for tools that do not require human approval; when present it identifies the exact approved request.
- `output_json` and `error`, nullable until available.
- `created_at`, `started_at`, and `finished_at`.

Enforce uniqueness on `(execution_id, agent_id, call_index)`. Store the record before invoking the handler. Persist the output and terminal status immediately after the handler returns.

The invocation record is an audit and recovery ledger, not proof that a remote action happened. A crash while a record is `running` is an uncertain outcome.

## Tool contract compatibility

Each registered tool declares a `contract_version` (default `1`). The invocation ledger stores a SHA-256 fingerprint of that version, the tool name, JSON parameter schema, approval requirement, and idempotency metadata. Tool owners must bump `contract_version` whenever handler behavior or the argument/output contract changes. Recovery rejects a saved invocation whose fingerprint differs from the current registration. Legacy succeeded results without a fingerprint may be reused because the handler is not re-executed; legacy prepared, running, or failed invocations without a fingerprint are blocked.

## Tool idempotency contract

Tool registration now supports an explicit opt-in contract: `supports_idempotency=True`, an `idempotency_key_parameter` that the handler accepts as a keyword, and a positive `idempotency_retention_seconds` value. Registration validates the handler signature and required metadata. The executor injects the stable key generated from workflow execution ID, agent ID, and invocation index; callers cannot supply or override this reserved parameter.

For a `succeeded` record with matching identity, the persisted output is returned without calling the handler. A `running` or `failed` record is retried only when the tool explicitly opts in and the invocation is still within the declared retention window. The same idempotency key is passed on every retry, and an attempt counter is persisted. Without the opt-in contract, or after the retention window expires, the invocation remains blocked for manual reconciliation. A `prepared` record can be safely started because the handler is only called after the transition to `running` is durable.

The platform cannot verify that a downstream service honors the key or retains deduplication state for the declared period. The tool owner must provide that external guarantee; this is not an exactly-once guarantee from the platform.

## Model-response replay

The runtime now stores an append-only transcript per execution, agent, and agent attempt. Each message has a stable sequence position: the initial user message is stored first, assistant messages containing tool calls are stored before any handler runs, tool-result messages are stored after the invocation result is durable, and the final assistant response is stored last. Re-appending identical content at a position is idempotent, while changed content at an existing position is rejected. The LLM runner now has an explicit transcript-replay path for controlled recovery tests and orchestration. It restores the saved message order, validates the original user input, reuses successful invocation outputs without rerunning handlers, and reconstructs a missing tool-result transcript entry from the durable invocation ledger. It fails closed on sequence gaps, mismatched inputs, changed tool identities, or out-of-order tool results. This replay path is connected to the owner-scoped workflow resume service. On API startup, interrupted executions are also automatically passed through the same strict preflight and replay path; unsafe executions remain interrupted for manual reconciliation. Transcript records can contain sensitive prompts, arguments, and outputs, so database access and retention must be controlled.

Stable invocation indexes alone are insufficient if the model changes its tool-call sequence after restart. The runtime must persist the assistant tool-call message and the corresponding tool results as a per-agent continuation checkpoint, or otherwise prove that replay is following the same ordered call sequence.

On resume, the runner should first load the persisted transcript. It must not ask the model to regenerate already-issued tool calls. After reconciling any uncertain invocation, it should append the stored tool result and continue the conversation from the exact saved transcript.

If a crash occurs before a model response containing tool calls is durably stored, no tool may have run yet. If a crash occurs after the response is stored, its calls become the authoritative sequence for recovery.

## Approval recovery

Approval and invocation are separate states:

- `pending`: waiting for a human decision; no handler may run.
- `approved`: authorization exists, but the tool may not have started.
- `rejected`: the handler must never run for that approval.
- `interrupted`: the previous process no longer owns the waiting task; this is not an approval.
- Invocation states are tracked separately in `workflow_tool_invocations`.

A resumed workflow must not silently treat an old pending approval as approved. The first implementation should require a fresh human decision for any approval whose execution was not durably started. If the approval was approved and the invocation is already recorded as succeeded, reuse the stored result. If it was approved and the invocation is uncertain, follow the tool idempotency rules above.

Implemented linkage: each approval stores the agent call index and canonical argument fingerprint. After approval, the tool invocation record stores the exact `approval_id`; repository preparation verifies that the approval is approved and that execution, agent, call index, tool name, and fingerprint all match. The executor fails closed if durable invocation persistence is enabled but the approval handler does not return the exact approval ID. This prevents approval reuse for a different call identity. Pending and rejected approvals still create no invocation record. The approval API retains its existing owner/approver authorization checks.

## Resume eligibility

A workflow containing tool-calling agents may be resumed only if all of the following hold:

1. The workflow is interrupted and the authenticated owner matches.
2. The saved workflow definition and every required registered tool are available and permitted by the current runner.
3. Each unfinished tool agent has either no transcript and no invocation records (the model has not issued a durable call), or exactly one contiguous transcript attempt at attempt index zero. Multiple or non-zero attempts are rejected because invocation positions are not yet attempt-scoped.
4. Invocation records form a contiguous prefix of the saved tool-call sequence and match each tool name and canonical argument fingerprint. A `succeeded` result can be reused; a `prepared` invocation can be started; a `running` or `failed` invocation is eligible only when its tool opted into idempotency, has a stable key, and remains inside its declared retention window.
5. Every existing invocation for an approval-required tool has an approved record matching execution, agent, call index, tool name, and argument fingerprint. If an approval was pending when the worker lease expired, startup marks it interrupted and replay requires a fresh human decision. A live worker's pending approval is not interrupted by another API process starting.
6. Any saved tool-result message matches a succeeded invocation's persisted output. No transcript gap, unpaired tool result, call-order mismatch, or uncertain non-idempotent outcome is present.

Otherwise return a conflict and leave the workflow interrupted for manual reconciliation. If a transcript mismatch is discovered during replay, the service also returns the execution to `interrupted` rather than marking it completed.

## Implementation sequence

1. [Complete] Add the invocation model, migration, repository methods, and persistence tests. Do not change resume eligibility.
2. [Complete] Add explicit tool idempotency metadata, stable handler-key delivery, retention-window enforcement, and validation tests.
3. [Transcript persistence complete] Persist per-agent model/tool transcripts. Crash-boundary and replay tests remain required.
4. [Complete] Link approvals to exact invocation identities and test mismatch rejection. Restart behavior across all approval/invocation states remains part of the recovery test phase.
5. [Complete] Add owner-scoped tool-calling resume behind strict eligibility checks. Keep non-idempotent or ambiguous calls blocked.
6. Remaining limits: one transcript attempt per tool agent, no cluster-wide scheduler or fencing token for arbitrary external services.

## Required failure-injection tests

- Crash after a tool-call response is stored but before any invocation starts; replay should safely start the prepared operation.
- Crash after invocation is marked running but before the handler is called; non-idempotent replay must remain blocked.
- Crash after the external handler succeeds but before its output is persisted; non-idempotent replay must remain blocked, while an opted-in idempotent handler must retry with the same key and deduplicate the side effect.
- Retry an idempotent handler with the same key and verify downstream deduplication.
- Attempt to replay with changed arguments or tool name and verify fail-closed behavior.
- Reuse a succeeded invocation and verify the handler is not called again.
- Restart with pending, approved, rejected, and interrupted approvals.
- Verify that a pending approval never runs a tool and that an approval cannot be reused for a different invocation.
- Verify owner scoping and that existing tool-free recovery remains unchanged.

## Automatic startup recovery

When the API starts, and periodically while it remains running, it marks active executions with missing or expired worker leases as interrupted, then attempts to resume every interrupted execution in oldest-first order. The periodic scan is important when a process starts while another worker's lease is still valid but that worker later disappears. Recovery uses the same owner-independent internal path and strict checkpoint, transcript, tool-contract, approval, and idempotency validation as the explicit resume endpoint. Durable execution leases ensure that only one API process can claim a particular run when several processes start against the same database. A run that fails validation is reported in the application's `workflow_recovery_report` and remains interrupted; startup continues with the remaining runs. Set `auto_resume_interrupted=False` in `create_app` to disable automatic recovery for an embedded deployment.

## Operational limitation

Even with this design, a non-idempotent external service can leave an ambiguous outcome if the process dies after the side effect but before the platform records success. Such an invocation must remain blocked until an operator reconciles it with the external system. This is safer than silently duplicating the action.
