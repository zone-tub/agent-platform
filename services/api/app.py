import json
import hmac
import os
from typing import Any

from fastapi import FastAPI, Header, HTTPException
from fastapi.responses import StreamingResponse
from pydantic import BaseModel, Field

from engine.agents.base import Agent, AgentCondition
from engine.runtime import create_default_workflow_service
from engine.execution.errors import WorkflowValidationError
from engine.workflows import WorkflowDefinition, WorkflowExecutionService, WorkflowMode


class AgentConditionRequest(BaseModel):
    source_agent_id: str = Field(min_length=1)
    field_path: str = Field(min_length=1)
    equals: Any


class AgentRequest(BaseModel):
    id: str
    name: str
    instructions: str
    model: str | None = None
    tools: list[str] = Field(default_factory=list)
    max_retries: int = Field(default=0, ge=0)
    timeout_seconds: float | None = Field(default=None, gt=0)
    condition: AgentConditionRequest | None = None
    depends_on: list[str] = Field(default_factory=list)


class ApprovalDecisionRequest(BaseModel):
    approved: bool


class WorkflowRunRequest(BaseModel):
    name: str
    task: str
    mode: WorkflowMode = WorkflowMode.SEQUENTIAL
    agents: list[AgentRequest]
    max_concurrency: int = Field(default=10, ge=1)
    timeout_seconds: float | None = Field(default=None, gt=0)


def create_app(
    workflow_service: WorkflowExecutionService | None = None,
    *,
    approval_token: str | None = None,
) -> FastAPI:
    application = FastAPI(
        title="Agent Platform API",
        version="0.2.0",
        description="Build and orchestrate collaborative AI agents.",
    )
    application.state.workflow_service = workflow_service
    application.state.approval_token = approval_token or os.environ.get("AGENT_PLATFORM_APPROVAL_TOKEN")

    def require_approval_token(provided: str | None) -> None:
        expected = application.state.approval_token
        if not expected:
            raise HTTPException(status_code=503, detail="Human approval API is not configured.")
        if provided is None or not hmac.compare_digest(provided, expected):
            raise HTTPException(status_code=401, detail="A valid X-Approval-Token header is required.")

    @application.get("/health", tags=["system"])
    async def health() -> dict[str, str]:
        return {"status": "ok"}

    @application.post("/workflows/runs", tags=["workflows"], status_code=202)
    async def start_workflow(request: WorkflowRunRequest) -> dict[str, str]:
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        try:
            definition = WorkflowDefinition(
                name=request.name,
                agents=tuple(
                    Agent(
                        id=item.id,
                        name=item.name,
                        instructions=item.instructions,
                        model=item.model,
                        tools=tuple(item.tools),
                        depends_on=tuple(item.depends_on),
                        max_retries=item.max_retries,
                        timeout_seconds=item.timeout_seconds,
                        condition=(
                            AgentCondition(
                                source_agent_id=item.condition.source_agent_id,
                                field_path=item.condition.field_path,
                                equals=item.condition.equals,
                            )
                            if item.condition is not None else None
                        ),
                    )
                    for item in request.agents
                ),
                mode=request.mode,
                max_concurrency=request.max_concurrency,
                timeout_seconds=request.timeout_seconds,
            )
            execution_id = await service.start(definition, request.task)
        except (ValueError, WorkflowValidationError) as exc:
            raise HTTPException(status_code=422, detail=str(exc)) from exc
        return {"execution_id": execution_id, "status": "queued"}

    @application.get("/workflows/runs", tags=["workflows"])
    async def list_workflows(limit: int = 50) -> list[dict[str, Any]]:
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        if limit < 1 or limit > 200:
            raise HTTPException(status_code=422, detail="Limit must be between 1 and 200.")
        return [
            {
                "execution_id": item["execution_id"],
                "workflow_name": item["workflow_name"],
                "status": item["status"],
                "task": item["task"],
                "started_at": item["started_at"].isoformat(),
                "finished_at": item["finished_at"].isoformat() if item["finished_at"] else None,
                "results": [
                    {key: value for key, value in result.items() if key != "usage" or value is not None}
                    for result in item["results"]
                ],
                "error": item["error"],
            }
            for item in service.list_executions(limit)
        ]

    @application.get("/workflows/runs/{execution_id}", tags=["workflows"])
    async def get_workflow(execution_id: str) -> dict[str, Any]:
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        snapshot = service.get(execution_id)
        if snapshot is None:
            raise HTTPException(status_code=404, detail="Workflow execution not found.")
        return {
            "execution_id": snapshot.execution_id,
            "workflow_name": snapshot.workflow_name,
            "status": snapshot.status,
            "task": snapshot.task,
            "started_at": snapshot.started_at.isoformat(),
            "finished_at": snapshot.finished_at.isoformat() if snapshot.finished_at else None,
            "results": [
                {**{"agent_id": result.agent_id, "output": result.output}, **({"usage": result.usage} if result.usage is not None else {})}
                for result in snapshot.results
            ],
            "error": snapshot.error,
        }

    @application.get("/workflows/runs/{execution_id}/events/history", tags=["workflows"])
    async def get_workflow_event_history(execution_id: str) -> list[dict[str, Any]]:
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        if service.get(execution_id) is None:
            raise HTTPException(status_code=404, detail="Workflow execution not found.")
        return [
            {
                "name": event.name,
                "timestamp": event.timestamp.isoformat(),
                "workflow_id": event.workflow_id,
                "agent_id": event.agent_id,
                "data": event.data,
            }
            for event in (service.events(execution_id) or ())
        ]

    @application.get("/workflows/runs/{execution_id}/events", tags=["workflows"])
    async def stream_workflow_events(execution_id: str) -> StreamingResponse:
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        if service.get(execution_id) is None:
            raise HTTPException(status_code=404, detail="Workflow execution not found.")

        async def event_stream():
            async for event in service.stream(execution_id):
                payload = {
                    "name": event.name,
                    "timestamp": event.timestamp.isoformat(),
                    "workflow_id": event.workflow_id,
                    "agent_id": event.agent_id,
                    "data": event.data,
                }
                yield f"data: {json.dumps(payload, default=str)}\n\n"

        return StreamingResponse(event_stream(), media_type="text/event-stream")


    @application.get("/workflows/runs/{execution_id}/approvals", tags=["approvals"])
    async def list_workflow_approvals(
        execution_id: str,
        x_approval_token: str | None = Header(default=None),
    ) -> list[dict[str, Any]]:
        require_approval_token(x_approval_token)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        approvals = service.approvals(execution_id)
        if approvals is None:
            raise HTTPException(status_code=404, detail="Workflow execution not found.")
        return [
            {
                "approval_id": item.approval_id,
                "execution_id": item.execution_id,
                "agent_id": item.agent_id,
                "tool_name": item.tool_name,
                "arguments": item.arguments,
                "status": item.status,
                "created_at": item.created_at.isoformat(),
                "resolved_at": item.resolved_at.isoformat() if item.resolved_at else None,
            }
            for item in approvals
        ]

    @application.post("/workflows/approvals/{approval_id}/decision", tags=["approvals"])
    async def decide_workflow_approval(
        approval_id: str,
        request: ApprovalDecisionRequest,
        x_approval_token: str | None = Header(default=None),
    ) -> dict[str, Any]:
        require_approval_token(x_approval_token)
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        approval = await service.decide_approval(approval_id, request.approved)
        if approval is None:
            raise HTTPException(status_code=404, detail="Pending approval not found or already decided.")
        return {
            "approval_id": approval.approval_id,
            "execution_id": approval.execution_id,
            "status": approval.status,
            "resolved_at": approval.resolved_at.isoformat() if approval.resolved_at else None,
        }

    @application.delete("/workflows/runs/{execution_id}", tags=["workflows"])
    async def cancel_workflow(execution_id: str) -> dict[str, bool]:
        service = application.state.workflow_service
        if service is None:
            raise HTTPException(status_code=503, detail="Workflow runtime is not configured.")
        if service.get(execution_id) is None:
            raise HTTPException(status_code=404, detail="Workflow execution not found.")
        return {"cancelled": await service.cancel(execution_id)}

    return application


app = create_app(create_default_workflow_service())
