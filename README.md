# Agent Platform

An open-source platform for building, orchestrating, and deploying collaborative AI agents.

> **Status:** Early development. APIs and architecture are evolving.

## Vision

Agent Platform combines a visual workflow builder with a developer SDK and an extensible agent runtime. Developers will be able to define agents in Python, while other users can compose workflows visually.

## Project principles

- **Provider-agnostic:** avoid coupling the runtime to one model vendor.
- **Developer-friendly:** expose a clear Python API as well as an HTTP API.
- **Observable:** make execution state, events, errors, and outputs inspectable.
- **Human-controlled:** support approval gates before sensitive actions.
- **Extensible:** tools, model providers, and workflow nodes should be pluggable.
- **Safe by default:** tool permissions and execution boundaries are explicit.

## Repository layout

```text
apps/
  web/                 # Planned visual workflow builder
services/
  api/                 # FastAPI application
engine/
  agents/              # Agent abstractions
  execution/           # Workflow execution
  events/              # Runtime events
tests/
  engine/              # Engine tests
docs/                  # Architecture and contributor docs
```

## Quick start

Requirements: Python 3.11+

```bash
python -m venv .venv
# Windows PowerShell:
.venv\Scripts\Activate.ps1
# macOS/Linux:
# source .venv/bin/activate

python -m pip install -e ".[dev]"
uvicorn services.api.app:app --reload
```

Open http://127.0.0.1:8000/docs to explore the API.

## Current scope

The first milestone is a small, testable orchestration core:
1. Define agents with stable IDs and instructions.
2. Execute a workflow in a predictable order.
3. Emit lifecycle events.
4. Return structured outputs and errors.

Model-provider integrations, persistent memory, distributed execution, and the visual editor will be added incrementally.

## Development

```bash
pytest
```

See [CONTRIBUTING.md](CONTRIBUTING.md) for contribution guidelines.

## License

MIT. See [LICENSE](LICENSE).
