import asyncio

import pytest

from engine.agents.base import Agent, AgentContext, AgentResult
from engine.execution.errors import WorkflowValidationError
from engine.workflows import WorkflowDefinition, WorkflowExecutionService


class RecordingRunner:
    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        await asyncio.sleep(0)
        previous = context.state.get("previous_output")
        return AgentResult(agent_id=agent.id, output=f"{agent.id}:{context.task}:{previous}")


@pytest.mark.asyncio
async def test_service_runs_sequential_workflow_and_tracks_results():
    service = WorkflowExecutionService(RecordingRunner())
    definition = WorkflowDefinition(
        name="Research pipeline",
        agents=(
            Agent("researcher", "Researcher", "Find facts"),
            Agent("writer", "Writer", "Write a summary"),
        ),
    )

    execution_id = await service.start(definition, "Study agent systems")
    for _ in range(20):
        snapshot = service.get(execution_id)
        if snapshot.status in {"completed", "failed"}:
            break
        await asyncio.sleep(0)

    snapshot = service.get(execution_id)
    assert snapshot.status == "completed"
    assert [item.agent_id for item in snapshot.results] == ["researcher", "writer"]
    assert "researcher:Study agent systems:None" in snapshot.results[0].output
    assert "researcher:Study agent systems:None" in snapshot.results[1].output


@pytest.mark.asyncio
async def test_service_publishes_runtime_events():
    service = WorkflowExecutionService(RecordingRunner())
    definition = WorkflowDefinition(
        name="One agent",
        agents=(Agent("a", "Agent A", "Do work"),),
    )
    execution_id = await service.start(definition, "Run")
    for _ in range(20):
        snapshot = service.get(execution_id)
        if snapshot.status == "completed":
            break
        await asyncio.sleep(0)

    events = service.events(execution_id)
    assert events is not None
    assert [event.name for event in events] == [
        "workflow.started",
        "agent.started",
        "agent.completed",
        "workflow.completed",
    ]


@pytest.mark.asyncio
async def test_service_can_cancel_running_workflow():
    class SlowRunner:
        async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
            await asyncio.sleep(10)
            return AgentResult(agent.id, "done")

    service = WorkflowExecutionService(SlowRunner())
    definition = WorkflowDefinition(
        name="Slow",
        agents=(Agent("a", "Agent A", "Wait"),),
    )
    execution_id = await service.start(definition, "Wait")
    await asyncio.sleep(0)
    assert await service.cancel(execution_id) is True
    assert service.get(execution_id).status == "cancelled"


def test_workflow_definition_rejects_duplicate_agent_ids():
    with pytest.raises(WorkflowValidationError, match="Agent IDs must be unique"):
        WorkflowDefinition(
            name="Invalid",
            agents=(
                Agent("same", "A", "First"),
                Agent("same", "B", "Second"),
            ),
        )


def test_workflow_definition_rejects_empty_name():
    with pytest.raises(WorkflowValidationError, match="name"):
        WorkflowDefinition(name=" ", agents=(Agent("a", "A", "Work"),))


@pytest.mark.asyncio
async def test_api_starts_and_reports_workflow_execution():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    service = WorkflowExecutionService(RecordingRunner())
    app = create_app(service)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "API workflow",
                "task": "Test API execution",
                "agents": [
                    {"id": "researcher", "name": "Researcher", "instructions": "Research"},
                    {"id": "writer", "name": "Writer", "instructions": "Write"},
                ],
            },
        )
        assert response.status_code == 202
        execution_id = response.json()["execution_id"]

        for _ in range(20):
            status_response = await client.get(f"/workflows/runs/{execution_id}")
            if status_response.json()["status"] == "completed":
                break
            await asyncio.sleep(0)

        assert status_response.status_code == 200
        assert status_response.json()["status"] == "completed"
        assert len(status_response.json()["results"]) == 2


@pytest.mark.asyncio
async def test_api_returns_503_without_configured_runtime():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
    ) as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "API workflow",
                "task": "Test",
                "agents": [{"id": "a", "name": "A", "instructions": "Work"}],
            },
        )
    assert response.status_code == 503
