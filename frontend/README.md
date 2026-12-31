# Agent Platform — Frontend

The visual workflow studio for Agent Platform.

## Stack
- React + TypeScript
- Vite
- React Flow (@xyflow/react)
- Lucide icons and a custom CSS design system

## Run locally
From the repository root:

```bash
cd frontend
npm install
npm run dev
```

Open http://localhost:5173.

## Current capabilities
- Drag components from the library onto the canvas, or click to add them
- Connect nodes with workflow edges
- Configure node names, descriptions, agent model and system instructions
- Set per-agent retry counts and execution timeouts
- Set workflow-wide maximum agent concurrency and an optional workflow timeout
- Select registered, globally permitted tools for each agent from the authenticated runtime catalog
- Duplicate and delete nodes
- Save a browser-local draft and export the graph as JSON
- Save reusable workflow definitions to the API, including all canvas nodes, positions, node data and edges
- Browse immutable versions of owner-scoped saved definitions and load either the latest version or a specific historical version
- Canvas zoom, pan, fit-to-view and minimap

## Connect to the API

Start the FastAPI server from the repository root:

```bash
uvicorn services.api.app:app --reload
```

Configure a development API key in the server environment (the value must be at least 32 characters):

```powershell
$env:AGENT_PLATFORM_API_KEYS = '{"replace-with-a-long-random-key":{"subject":"local-user","roles":["user"]}}'
```

Open the studio, select the settings icon, enter the API base URL (normally `http://127.0.0.1:8000`), paste the bearer key, and test the connection. The key is kept in page memory and is not written to browser storage. Only the API base URL is remembered locally.

Use **Save to API** to create a new reusable definition or add a new immutable version to an existing definition with the same name. Use the saved-definition list in the connection dialog to load the latest version. Local Save continues to work without an API connection.

Set `AGENT_PLATFORM_CORS_ORIGINS` to a comma-separated list of exact frontend origins when hosting the UI separately. The development defaults allow `http://localhost:5173` and `http://127.0.0.1:5173`. Do not use wildcard origins.

## Execution integration boundary

- The Run workflow action submits AI agent nodes to `POST /workflows/runs`, loads durable event history from `GET /workflows/runs/{execution_id}/events/history`, and consumes the authenticated Server-Sent Events stream at `GET /workflows/runs/{execution_id}/events`.
- History and stream events are deduplicated in the UI, so events emitted immediately after submission are retained without appearing twice.
- If the event stream cannot be opened or disconnects, the UI falls back to polling the durable execution snapshot until a terminal state is reached (up to three minutes).
- Direct connections between AI agent nodes become graph dependencies.
- Condition nodes can gate a downstream agent by comparing a field in the connected source agent's JSON output with a JSON or text expected value. Connect one source agent to the condition node, then connect the condition node to the downstream agent.
- Trigger nodes remain visual-only. Output nodes highlight results from connected agent nodes after execution; they do not create a separate engine step.
- A Tool node connected from an agent attaches its selected registered tool to that agent; the model decides when to invoke it during the agent's tool-calling loop. Agent-level tool checkboxes remain available as an alternative. The API's `GET /tools` catalog only exposes tools allowed by the runtime's global `ToolPermissions`.
- The UI displays the latest 100 runtime events, can request cancellation, and falls back to status polling if the SSE stream is interrupted.
- Recent executions can be refreshed and inspected, including saved event history and agent outputs.
- Pending tool approvals can be reviewed and approved or rejected by API keys with the required approval role. Approval arguments are displayed as returned by the API, including server-side redactions.
- Workflow definition endpoints are owner-scoped. The editor sends canvas metadata alongside the engine definition so loading a saved definition restores the visual graph, not just its executable agent subset.
