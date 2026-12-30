# Agent Platform

An open-source platform for building, orchestrating, and deploying collaborative AI agents.

The project combines a visual workflow builder with a Python SDK and an extensible agent runtime.

## Project principles

- Provider-agnostic model integrations
- A Python API and an HTTP API
- Observable workflow execution
- Human approval for sensitive actions
- Explicit tool permissions
- Local deployment support

## Repository layout

```text
apps/web/              Visual workflow builder
services/api/          FastAPI application
engine/agents/         Agent definitions and runners
engine/execution/      Sequential and parallel execution strategies
engine/workflows/      Workflow definitions and execution service
engine/events/         Runtime events
engine/providers/      Model provider integrations
engine/tools/          Tool registry, permissions, and execution
tests/                 Automated tests
docs/                  Architecture and contributor docs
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

Run the API:

```bash
uvicorn services.api.app:app --reload
```

Run the tests:

```bash
pytest
```

The model provider currently supports OpenAI-compatible chat completion APIs. This includes hosted providers and local servers that expose the same API shape. Sequential workflows pass each result to the next agent. Parallel workflows start agents with the same initial workflow state and collect their results in the configured order. Tools can be registered with the runtime, restricted through an allowlist, and marked for approval before execution.

## License

MIT


## Current engine capabilities

- Sequential and parallel agent execution
- OpenAI-compatible model provider abstraction
- LLM tool-calling loop with structured function schemas
- Per-agent tool allowlists and global tool permissions
- Approval gates for sensitive tools
- Runtime events and FastAPI health endpoint
- Workflow execution IDs, status tracking, cancellation, and event streaming

Run the test suite:

```bash
python -m pytest -q -p no:cacheprovider
```

Tool-calling agents use the `tools` tuple on `Agent`. Register each tool in a
`ToolRegistry`, configure `ToolPermissions`, and pass the registry, permissions,
and a `ToolExecutor` to `LLMRunner`. Tools can declare JSON-schema parameters
through `Tool.parameters`.


## Workflow execution API

The API exposes workflow execution endpoints when a `WorkflowExecutionService`
is injected into `create_app`. The default exported `app` intentionally has no
model provider configured, so workflow-run requests return HTTP 503 until the
application is wired to a real `AgentRunner`.

- `POST /workflows/runs` starts a workflow and returns an execution ID.
- `GET /workflows/runs/{execution_id}` returns status and completed agent results.
- `GET /workflows/runs/{execution_id}/events` streams runtime events using SSE.
- `DELETE /workflows/runs/{execution_id}` requests cancellation.

The execution service currently keeps execution records in memory. Restarting
the API process clears those records; persistent storage and distributed
execution are later milestones.
