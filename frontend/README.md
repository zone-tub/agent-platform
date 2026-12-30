# Agent Platform — Frontend

The visual workflow studio for Agent Platform. This milestone provides the interactive editor foundation.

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
- Dark workflow studio shell with component library and inspector
- Drag components from the library onto the canvas, or click to add them
- Connect nodes with workflow edges
- Configure node names, descriptions, agent model and system instructions
- Duplicate and delete nodes
- Save a local draft in browser storage
- Export the current workflow graph as JSON
- Canvas zoom, pan, fit-to-view and minimap

## Integration status
This is the frontend foundation. Workflow execution, API-backed persistence, authentication, and live event monitoring will be connected in subsequent milestones. The Run workflow action currently explains that execution integration is not connected yet; it does not send a request to the backend.
