# Agent Platform

An open-source platform for building and orchestrating collaborative AI agents.

The project provides a Python workflow engine, a FastAPI interface, and an extensible agent runtime.

## Project principles

- Provider-agnostic model integrations
- A Python API and an HTTP API
- Observable workflow execution
- Human approval for sensitive actions
- Explicit tool permissions
- Local deployment support

## Visual workflow studio

A React + TypeScript frontend is available in [frontend/](frontend/). It includes a drag-and-drop workflow canvas, node inspector, local draft saving, owner-scoped server-side definition saving/loading with immutable version history, and JSON export.

Run the frontend locally:

```bash
cd frontend
npm install
npm run dev
```

The visual editor can connect to the FastAPI runtime using a bearer API key, submit AI-agent graph workflows, save and load owner-scoped reusable definitions (including full canvas layout and connections), monitor durable event history and live execution events, fall back to status polling if streaming is interrupted, cancel active runs, and inspect recent executions with saved agent outputs. Trigger, tool, and output blocks are still visual-only; condition blocks can gate a downstream agent based on a field in the connected source agent's JSON output. The studio can display and resolve backend tool-approval requests for authorized approver keys. Agent nodes can select tools exposed by the authenticated runtime's registered and globally permitted tool catalog and configure per-agent retry and timeout limits plus workflow-wide concurrency and timeout limits; Tool nodes can attach registered tools to connected agents; invocation still happens inside the agent's tool-calling loop, while trigger nodes remain visual-only. Output nodes highlight results from connected agents in the studio. Server-side definition saves create immutable versions; browser-local drafts and JSON export remain available. See [frontend/README.md](frontend/README.md) for setup and security notes.

## Repository layout

```text
.github/workflows/     GitHub Actions test workflow
alembic/               Database migrations
engine/agents/         Agent definitions and runners
engine/execution/      Sequential, parallel, and dependency-graph execution strategies
engine/workflows/      Workflow definitions and execution service
engine/events/         Runtime events
engine/providers/      Model provider integrations
engine/tools/          Tool registry, permissions, and execution
services/api/          FastAPI application
examples/              Runnable API examples
tests/                 Automated tests
```

## Development

Requires Python 3.11 or newer.

```bash
python -m venv .venv
```

Windows PowerShell:

```powershell
.venv\Scripts\Activate.ps1
```

macOS and Linux:

```bash
source .venv/bin/activate
```

Install the project and development dependencies:

```bash
python -m pip install -e ".[dev]"
```

Configure at least one API key before calling protected endpoints. The server accepts a JSON object mapping each key (minimum 32 characters) to a subject and roles:

```powershell
$env:AGENT_PLATFORM_API_KEYS = '{"replace-with-a-long-random-key":{"subject":"local-user","roles":["user"]}}'
$env:AGENT_PLATFORM_CLIENT_API_KEY = "replace-with-a-long-random-key"
```

Use the same key as the bearer token in API requests. Keep both values out of source control. The example client reads `AGENT_PLATFORM_CLIENT_API_KEY` and sends it as an Authorization header.

Run the API:

```bash
uvicorn services.api.app:app --reload
```

Run the tests:

```bash
pytest
```

The model provider currently supports OpenAI-compatible chat completion APIs. This includes hosted providers and local servers that expose the same API shape. Sequential workflows pass each result to the next agent and can conditionally skip agents based on structured fields in earlier agent outputs. Parallel workflows start agents with the same initial workflow state and collect their results in the configured order. Tools can be registered with the runtime, restricted through an allowlist, and marked for approval before execution.

## Current engine capabilities

- Sequential, parallel, and dependency-graph agent execution
- Conditional sequential agents with nested output-field comparisons and skip events
- OpenAI-compatible model provider abstraction
- LLM tool-calling loop with structured function schemas
- Per-agent tool allowlists and global tool permissions
- In-process human approval requests that pause workflows until an explicit decision
- Runtime events and FastAPI health endpoint
- Workflow execution IDs, status tracking, cancellation, and live event streaming
- Per-agent execution durations, attempt timing, retry timing, and failure timing in runtime events
- Model token usage captured per agent, aggregated across tool-calling rounds, and persisted with execution results
- Successful agent outputs and token usage persisted immediately as per-agent workflow checkpoints
- Durable tool invocation ledger with stable invocation IDs, call-position uniqueness, argument fingerprints, lifecycle states, and optional idempotency keys
- Append-only per-agent model/tool transcripts with controlled replay and durable tool-result reconciliation
- Queryable persisted workflow event history through the HTTP API
- Immutable, numbered workflow-definition versions linked to each execution, plus execution snapshots, agent outputs, and runtime events

Model providers that return OpenAI-compatible `usage` data expose prompt, completion, and total token counts on each agent result. Counts are accumulated across all model requests made during tool-calling rounds and are included in persisted workflow results and `agent.completed` events. Providers that omit usage data leave the field unset; the runtime does not estimate token counts or costs.

Tool-calling agents use the `tools` tuple on `Agent`. Register each tool in a `ToolRegistry`, configure `ToolPermissions`, and pass the registry, permissions, and a `ToolExecutor` to `LLMRunner`. Tools can declare JSON-schema parameters through `Tool.parameters` and an explicit `contract_version` (default `1`). Bump the version whenever tool behavior or its argument/output contract changes; the invocation ledger fingerprints the declared version, schema, approval requirement, and idempotency settings so recovery rejects incompatible tool definitions.

## Configuring a model-backed runtime

The exported FastAPI application creates a model-backed workflow runtime when the required environment variables are present. For an OpenAI-hosted model, configure:

```powershell
$env:AGENT_PLATFORM_MODEL = "your-model-name"
$env:AGENT_PLATFORM_API_KEY = "your-api-key"
```

For a local OpenAI-compatible server such as Ollama, configure its API base URL and model name. A key is optional for local servers:

```powershell
$env:AGENT_PLATFORM_MODEL = "qwen2.5:7b"
$env:AGENT_PLATFORM_BASE_URL = "http://localhost:11434/v1"
```

Optional request timeout (seconds): `AGENT_PLATFORM_MODEL_TIMEOUT` (default: `60`). If no model is configured, the API starts in health-only mode and workflow endpoints return HTTP 503. Never commit API keys to the repository.

## Workflow execution API

The API exposes workflow execution endpoints when a `WorkflowExecutionService` is available. The exported `app` calls `create_default_workflow_service()` at startup: when `AGENT_PLATFORM_MODEL` and the required provider settings are configured, workflow routes are enabled; otherwise the app remains in health-only mode and workflow-run requests return HTTP 503. Tests and custom deployments can inject a `WorkflowExecutionService` into `create_app`.

- `GET /tools` lists the authenticated runtime's registered tools that are permitted by its global tool allowlist; handler implementations and internal runtime objects are never returned.
- `POST /workflows/runs` starts a workflow and returns an execution ID.
- `GET /workflows/definitions/{name}/versions` lists the authenticated owner’s saved versions of a workflow.
- `GET /workflows/definitions/{name}/versions/{version}` returns one saved definition; another owner’s version is reported as not found.
- `GET /workflows/runs?limit=50` returns persisted execution history.
- `GET /workflows/runs/{execution_id}` returns status, completed agent results, the immutable workflow version number, and the exact workflow definition snapshot used for that run.
- `GET /workflows/runs/{execution_id}/events` streams runtime events using SSE.
- `GET /workflows/runs/{execution_id}/events/history` returns the persisted event timeline as JSON.
- `DELETE /workflows/runs/{execution_id}` requests cancellation.
- `POST /workflows/runs/{execution_id}/resume` explicitly resumes an interrupted workflow from its durable agent checkpoints. The request is owner-scoped and returns HTTP 409 when the run is not interrupted or cannot be safely replayed. On API startup and periodically thereafter, the service attempts to resume interrupted executions automatically, including runs whose previous worker lease expires after this process starts; unsafe or ambiguous runs remain interrupted for manual reconciliation. Disable this behavior with `create_app(..., auto_resume_interrupted=False)` when embedding the API.

## Safe tool-call recovery

The tool invocation ledger is wired into model-driven tool execution. Before a handler is called, the runtime persists a prepared invocation and then marks it running; after the handler returns, it persists the result as succeeded. Each invocation is identified by execution, agent, and a stable per-agent call index, with a canonical JSON SHA-256 argument fingerprint and a deterministic idempotency key. Repeated calls at the same position with the same identity reuse a persisted succeeded result rather than calling the handler again. A different tool or argument fingerprint at an existing position is rejected.

An invocation found in `running` or `failed` is blocked from replay because the external side effect may already have occurred. A `prepared` invocation can proceed because the handler is only called after the durable transition to `running`. If persisting a successful handler result fails, the record remains `running` and is therefore blocked rather than replayed. Human approval happens before the invocation is prepared, so rejected approvals do not create tool invocation records. Each approval stores its agent call index and canonical argument fingerprint; the invocation record stores the exact approved `approval_id`, and repository preparation verifies the execution, agent, call index, tool name, and fingerprint before allowing the handler to run. Persisted tool execution fails closed if the approval handler does not return that exact approval ID. Tools can explicitly opt into idempotent retries by setting `supports_idempotency=True`, naming an `idempotency_key_parameter` accepted by the handler, and declaring a positive `idempotency_retention_seconds` window. The executor injects the same stable key into every retry. Uncertain `running` and `failed` invocations are retried only when the tool has opted in and the invocation is still within that declared retention window; expired keys remain blocked. The tool owner is responsible for ensuring the downstream service actually honors the key and retains deduplication state for at least the declared period. The platform cannot guarantee exactly-once execution on its own. Every new invocation also stores a fingerprint of the registered tool contract. Recovery rejects a changed fingerprint; legacy succeeded results without a fingerprint can be reused, but legacy prepared or uncertain invocations are blocked.

Tool-calling workflows can now resume only when strict transcript and invocation preflight checks pass. The runtime now persists an ordered, append-only per-agent transcript for each attempt: the initial user message, each assistant tool-call response before handlers run, each tool result after it is persisted, and the final assistant response. Transcript positions are unique and immutable; writing different content to an existing position fails closed. The LLM runner also exposes an explicit transcript-replay path for controlled recovery: it restores the saved message order, validates the original input, reuses succeeded tool invocation results without repeating handlers, and reconstructs missing tool-result transcript entries from the durable invocation ledger. Sequence gaps, mismatched inputs, changed tool identities, and out-of-order tool results fail closed. The owner-scoped workflow resume endpoint uses this path only after validating the registered tool configuration, transcript sequence, call identities, approval linkage, invocation states, and idempotency retention windows. Recovery currently supports only a single saved transcript attempt per tool agent; ambiguous or uncertain non-idempotent calls remain blocked.

Transcripts can contain prompts, tool arguments, and tool outputs, including sensitive values. Restrict database access, apply appropriate retention and backup controls, and avoid placing credentials or secrets in prompts and tool arguments. Approval API redaction does not redact transcript records. Approval-to-invocation linkage, external idempotency contracts, transcript replay, and strict resume preflight are implemented. Recovery remains limited to a single saved attempt per tool agent; ambiguous outcomes remain blocked; see [docs/safe-tool-recovery.md](docs/safe-tool-recovery.md).

## Persistent workflow storage

Workflow definitions, execution snapshots, agent outputs, and runtime events are stored through SQLAlchemy. SQLite is the default for local development. Set `AGENT_PLATFORM_DATABASE_URL` to a PostgreSQL SQLAlchemy URL to use PostgreSQL:

```powershell
$env:AGENT_PLATFORM_DATABASE_URL = "postgresql+psycopg://USER:PASSWORD@localhost:5432/agent_platform"
```

Install the PostgreSQL driver with the project dependencies:

```bash
python -m pip install -e ".[dev]"
```

Database schema changes are managed with Alembic. The approval-history table is introduced by migration `0002_tool_approvals`, workflow ownership by `0003_execution_owner`, approval decision attribution by `0004_approval_decided_by`, persistent API-key records by `0005_api_keys`, API-key administration audit history by `0006_api_key_events`, immutable workflow-definition versions by `0007_workflow_versions`, owner-scoped workflow version history by `0008_workflow_version_owner`, safe legacy workflow-version owner backfill by `0009_backfill_workflow_version_owner`, durable per-agent execution checkpoints by `0010_workflow_agent_checkpoints`, durable tool invocation lifecycle records by `0011_workflow_tool_invocations`, ordered per-agent model/tool transcripts by `0012_workflow_agent_transcripts`, tool invocation retry counters by `0013_tool_invocation_attempt_count`, exact approval linkage by `0014_approval_invocation_linkage`, tool contract fingerprints by `0015_tool_contract_fingerprint`, durable worker lease storage by `0016_workflow_execution_leases`, durable cross-process cancellation requests by `0017_execution_cancel_requests`, and the shared agent concurrency slot pool by `0018_workflow_agent_slots`. Apply migrations before starting the API or using a new database:

```powershell
python -m alembic upgrade head
```

To inspect the current schema revision:

```powershell
python -m alembic current
```

After changing SQLAlchemy models, generate and review a migration with:

```powershell
python -m alembic revision --autogenerate -m "describe schema change"
```

The repository retains SQLAlchemy `create_all` as a development bootstrap for backward compatibility; Alembic is the versioned schema-change path and should be run in deployment. For an existing database created before Alembic was introduced, back it up and mark the matching initial schema as applied once verified with `python -m alembic stamp 0001_initial` (do not run the initial upgrade against tables that already exist). Saving a reusable definition through the definition API stores a new immutable version; starting a workflow also stores a version for the exact definition submitted with that run. Version numbers increase globally per workflow name across owners, while version-history and version-detail access is scoped to the authenticated owner; this keeps the `(name, version)` database key unique even when different owners use the same workflow name. Every execution stores its version number and its own definition snapshot, so later edits never rewrite the configuration associated with older runs. The run-detail endpoint returns that exact snapshot. Users cannot inspect another owner’s saved definition even when workflow names collide. Migration `0009` assigns legacy versions to an owner only when matching execution history identifies exactly one distinct owner; ambiguous legacy versions remain unassigned and are not exposed through owner-scoped history. The current `workflow_definitions` table remains a latest-definition convenience record; historical versions are retained in `workflow_definition_versions`. The definition API reads the latest version from the owner-scoped version table rather than relying on the shared convenience row, so users with colliding workflow names cannot read one another's definitions. Persistent storage allows completed execution history to be retrieved after recreating the service or restarting the API. Each successful agent result is written immediately to `workflow_agent_checkpoints`, including its output and optional token usage, so completed work is not lost if a later agent or the process fails. An owner can explicitly resume an interrupted workflow with `POST /workflows/runs/{execution_id}/resume`; the runtime restores saved outputs and schedules only agents without checkpoints. On API startup and periodically thereafter, interrupted executions are automatically passed through the same strict resume checks; safe runs resume in the background, including after a stale lease expires, while unsafe or ambiguous runs remain interrupted. Tool-calling agents are resumed only when their saved transcript and invocation ledger pass strict identity, approval, status, and idempotency-retention checks. Uncertain non-idempotent calls, mismatched transcripts, and unsupported multi-attempt histories remain interrupted for manual reconciliation. Pending approvals are marked `interrupted` and are not resumed. Durable worker leases and cross-process approval polling allow multiple API processes to share a database safely for execution ownership. A database-backed slot pool enforces the shared agent concurrency cap across processes. Cancellation requests and live event streaming are now persisted and visible across API processes; the owning worker observes cancellation through its heartbeat and streams poll the durable event log. Cluster-wide scheduling and a separate pub/sub layer are not implemented.

## License

MIT


## Conditional agent execution

Sequential agents can declare a condition that checks a field in an earlier agent's structured output. The dependent agent runs only when the field equals the configured value; otherwise the runtime emits an `agent.skipped` event and continues the workflow.

Example request fragment:

```json
{
  "id": "writer",
  "name": "Writer",
  "instructions": "Write the approved report.",
  "condition": {
    "source_agent_id": "reviewer",
    "field_path": "review.approved",
    "equals": true
  }
}
```

The condition above reads `reviewer`'s output at `review.approved`. Conditions must reference an earlier agent and are currently supported only in sequential workflows. A missing field is treated as a non-match, so the conditional agent is skipped.


## Dependency graph workflows

Use `"mode": "graph"` and each agent's `depends_on` list to describe a directed acyclic workflow. Agents whose dependencies have completed are scheduled concurrently; downstream agents wait until all their dependencies finish. The runtime returns results in the order agents were declared in the request, regardless of execution order.

For example, a writer can depend on two independent agents:

```json
{
  "mode": "graph",
  "agents": [
    {
      "id": "writer",
      "name": "Writer",
      "instructions": "Combine both outputs.",
      "depends_on": ["research", "analysis"]
    },
    {
      "id": "research",
      "name": "Researcher",
      "instructions": "Gather source material."
    },
    {
      "id": "analysis",
      "name": "Analyst",
      "instructions": "Analyze the topic."
    }
  ]
}
```

Graph dependencies may reference agents declared later in the request. Unknown dependencies, self-dependencies, duplicate dependencies, and cycles are rejected before execution. Graph-mode agents receive the outputs of completed dependencies in `context.state["agent_outputs"]`. Conditions are also supported in graph mode when their source agent is listed in `depends_on`.


## Workflow execution limits

Workflow definitions support two runtime safety controls:

- `max_concurrency` limits how many agents from one workflow can actively call the runner at once. It defaults to `10` and must be a positive integer.
- `timeout_seconds` sets an optional wall-clock deadline for the complete workflow. When the deadline expires, active agent tasks are cancelled, the execution is persisted with status `timed_out`, and a `workflow.timed_out` event is emitted.
- `AGENT_PLATFORM_MAX_CONCURRENT_AGENTS` sets a cluster-wide cap shared by all API processes using the same database (default: `50`). The runtime claims expiring database-backed agent slots and renews them with the owning execution lease, so crashed workers do not hold capacity forever. Every API process must use the same configured value; startup fails if the existing database slot pool has a different capacity. Each workflow's `max_concurrency` is also enforced, so the effective limit is the lower of the workflow and cluster-wide limits.

## Human approval API

Sensitive tools move the workflow into `waiting_for_approval` while a human reviews the requested tool and arguments. The runtime emits `tool.approval.requested` and `tool.approval.resolved` events, and returns the workflow to `running` after all outstanding approvals have been decided. Configure API keys with `AGENT_PLATFORM_API_KEYS` as a JSON object whose keys are long random secrets (at least 32 characters) and whose values contain a stable subject and roles:

```json
{
  "replace-with-a-long-random-key-at-least-32-chars": {
    "subject": "reviewer-1",
    "roles": ["approver"]
  },
  "replace-with-another-long-random-key-32-chars": {
    "subject": "release-manager-1",
    "roles": ["release-manager"]
  }
}
```

Send keys with the standard `Authorization: Bearer <api-key>` header. The server compares supplied keys in constant time and does not return them. Use a secret manager or protected environment configuration; never commit real keys.

Each API-key principal may optionally include `not_before` and `expires_at` ISO 8601 timestamps. Both must include a timezone (UTC is recommended); a trailing `Z` is accepted. A key is rejected with HTTP 401 before its activation time and at or after its expiry time. If both are supplied, `not_before` must be earlier than `expires_at`. Malformed, timezone-naive, or null lifecycle timestamps are rejected when the application starts. Keys without either field remain active without a scheduled expiry. A principal may also set `"revoked": true` to disable a key immediately after the next API restart; the value must be a JSON boolean. Revoked keys are rejected with HTTP 401 even if their validity window has not ended. To rotate a key safely, add the replacement key first, deploy/restart so both keys are accepted, update clients to use the replacement, then mark the old key revoked (or remove it) and restart again. This overlap avoids an outage while clients migrate. For example:

```json
{
  "replace-with-a-long-random-key-at-least-32-chars": {
    "subject": "temporary-reviewer",
    "roles": ["approver"],
    "not_before": "2027-01-01T00:00:00Z",
    "expires_at": "2027-06-30T23:59:59Z",
    "revoked": false
  }
}
```

The environment-configured key map and its lifecycle metadata are loaded at application startup. In addition, an authenticated principal with the `admin` role can manage keys at runtime without restarting:

- `GET /admin/api-keys` lists key IDs, subjects, roles, validity windows, and revocation state. It never returns secret values.
- `POST /admin/api-keys` creates a key. Send JSON with `subject`, optional `roles`, and optional timezone-aware `not_before` / `expires_at`. The response returns the generated secret exactly once; store it securely.
- `PATCH /admin/api-keys/{key_id}` updates a key's subject, roles, activation time, or expiry. Omitted fields are unchanged; an explicit `null` clears a lifecycle timestamp.
- `DELETE /admin/api-keys/{key_id}` revokes a key immediately for subsequent authentication checks.
- `GET /admin/api-keys/{key_id}/events` returns the persisted administrative audit history, including actor, action, timestamp, and change details.

Runtime-created key secrets are stored only as SHA-256 digests; the raw secret is returned once and is not persisted. When a workflow service with SQLAlchemy persistence is configured, API-key metadata, digests, expiry, roles, and revocation state are stored in the same database and survive API restarts. Apply migrations through `0008_workflow_version_owner` before deploying this feature. In health-only mode without a workflow service/database, key management remains in-memory. Environment-configured keys are imported when absent; persisted revocation state is not silently reset on restart. Runtime admin endpoints require an active admin key, so retain a separate break-glass admin credential outside the runtime-managed keys. An `admin` role can approve every tool. By default, the `approver` role can approve tools. Override a tool's required roles with `AGENT_PLATFORM_TOOL_APPROVAL_ROLES`, a JSON object mapping tool names to role arrays, for example:

```json
{
  "deploy_production": ["release-manager"],
  "delete_customer_data": ["security-officer", "admin"]
}
```

A principal must hold at least one role configured for the requested tool, unless it has the `admin` role. The approval list and decision endpoints both require a configured approval role. Use `GET /workflows/runs/{execution_id}/approvals` to inspect requests and `POST /workflows/approvals/{approval_id}/decision` with `{"approved": true}` or `{"approved": false}` to decide. An approved call resumes and executes the tool; a rejected call fails the requesting agent and does not execute the tool.

Approval requests and decisions are stored in the SQLAlchemy database, including tool arguments, call index, canonical argument fingerprint, timestamps, and the authenticated subject that made each decision (`decided_by`). For persisted tool calls, the invocation ledger stores the approval ID and validates that it matches the exact execution, agent, call index, tool name, and argument fingerprint before invoking the handler. The approval decision response and `tool.approval.resolved` event expose this actor for auditability. The approval listing API redacts common secret-bearing argument keys recursively (including API keys, tokens, passwords, credentials, authorization values, and private keys) while retaining the original arguments internally for tool execution. Deployments can pass a custom `approval_redacted_fields` set to `create_app` to extend the field-name list. Redaction is based on argument key names; it is not a substitute for avoiding secrets in tool arguments or for encrypting data at rest. On service startup, pending approvals are changed to `interrupted` only when their execution has no active worker lease or its lease has expired; approvals for live executions remain pending and can be decided from another API process. The owning worker polls the durable decision state and continues the workflow. Completed approval history remains queryable after service recreation. Cancellation and live event streaming can be served by another API process through durable polling.

This API-key configuration is a lightweight deployment-level identity and role layer, not a user-management or identity-provider system. All workflow endpoints require a configured Bearer API key. New executions are tagged with the authenticated principal's `subject`; listing is scoped to that subject, and run details, event history/streaming, cancellation, and approval access return 404 for executions owned by another subject. Existing execution rows without an owner (created before migration `0003_execution_owner`) are not accessible through the authenticated API and should be reviewed or migrated deliberately. Environment-configured bootstrap keys are imported only when absent, so persisted role/expiry changes and revocations are not overwritten on restart. When SQLAlchemy persistence is configured, authentication reads the current key record from the shared database on every request, so role changes, newly created keys, expiry changes, and revocations are visible across API processes without waiting for a local cache refresh. Administrative list, update, revoke, and audit-history endpoints also read current persisted records. This adds a database lookup to authenticated requests; deployments should use a shared database with reliable transaction semantics. Authentication is shared-secret based; there is no OAuth/OIDC login or external identity-provider integration. Keep the API behind a trusted network until those capabilities and operational controls are in place.


Distributed worker coordination design: [docs/distributed-worker-coordination.md](docs/distributed-worker-coordination.md).
