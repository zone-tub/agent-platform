import asyncio
from datetime import datetime, timezone

import pytest

TEST_API_KEY = "test-api-key-that-is-longer-than-32-characters"
TEST_API_KEYS = {TEST_API_KEY: {"subject": "test-user", "roles": ["user", "approver"]}}

from engine.agents.base import Agent, AgentCondition, AgentContext, AgentResult
from engine.execution.errors import WorkflowValidationError
from engine.workflows import WorkflowDefinition, WorkflowExecutionService
from engine.workflows.service import ExecutionSnapshot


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
    app = create_app(service, api_keys=TEST_API_KEYS)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={"Authorization": f"Bearer {TEST_API_KEY}"}) as client:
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

        history_response = await client.get("/workflows/runs")
        assert history_response.status_code == 200
        assert any(
            item["execution_id"] == execution_id
            for item in history_response.json()
        )


@pytest.mark.asyncio
async def test_api_returns_503_without_configured_runtime():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    async with AsyncClient(
        transport=ASGITransport(app=create_app()),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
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


@pytest.mark.asyncio
async def test_execution_history_survives_service_recreation(tmp_path):
    from engine.persistence import WorkflowRepository

    database_url = f"sqlite:///{tmp_path / 'history.db'}"
    first_service = WorkflowExecutionService(
        RecordingRunner(), repository=WorkflowRepository(database_url)
    )
    definition = WorkflowDefinition(
        name="Persistent pipeline",
        agents=(Agent("researcher", "Researcher", "Research"),),
    )
    execution_id = await first_service.start(definition, "Persist this run")
    for _ in range(30):
        snapshot = first_service.get(execution_id)
        if snapshot.status == "completed":
            break
        await asyncio.sleep(0)

    second_service = WorkflowExecutionService(
        RecordingRunner(), repository=WorkflowRepository(database_url)
    )
    restored = second_service.get(execution_id)
    assert restored is not None
    assert restored.status == "completed"
    assert restored.workflow_name == "Persistent pipeline"
    assert restored.results[0].agent_id == "researcher"
    assert len(second_service.events(execution_id)) == 4



@pytest.mark.parametrize("status", ["queued", "running", "waiting_for_approval"])
def test_service_startup_marks_incomplete_persisted_runs_interrupted(tmp_path, status):
    from engine.persistence import WorkflowRepository

    database_url = f"sqlite:///{tmp_path / 'interrupted-runs.db'}"
    repository = WorkflowRepository(database_url)
    started_at = datetime.now(timezone.utc)
    snapshot = ExecutionSnapshot(
        execution_id=f"stale-{status}",
        workflow_name="Restart recovery",
        status=status,
        task="A run that was active before restart",
        started_at=started_at,
        finished_at=None,
    )
    repository.save_execution(
        snapshot,
        {"name": "Restart recovery", "agents": []},
        owner_id="recovery-test",
    )

    service = WorkflowExecutionService(RecordingRunner(), repository=repository)

    restored = service.get(snapshot.execution_id)
    assert restored is not None
    assert restored.status == "interrupted"
    assert restored.finished_at is not None
    assert restored.error == "Execution interrupted because its worker lease expired or was missing."

def test_repository_lists_execution_history(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'listing.db'}")
    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    snapshot = service.list_executions()
    assert snapshot == []

@pytest.mark.asyncio
async def test_api_applies_agent_retry_settings_and_exposes_retry_events():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class FlakyRunner:
        def __init__(self):
            self.calls = 0

        async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("temporary provider failure")
            return AgentResult(agent.id, {"status": "ok"})

    runner = FlakyRunner()
    service = WorkflowExecutionService(runner)
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "Retry integration",
                "task": "Exercise API retry settings",
                "agents": [{
                    "id": "researcher",
                    "name": "Researcher",
                    "instructions": "Research",
                    "max_retries": 1,
                    "timeout_seconds": 2,
                }],
            },
        )
        assert response.status_code == 202
        execution_id = response.json()["execution_id"]

        for _ in range(50):
            status_response = await client.get(f"/workflows/runs/{execution_id}")
            if status_response.json()["status"] in {"completed", "failed"}:
                break
            await asyncio.sleep(0)

        assert status_response.json()["status"] == "completed"
        assert status_response.json()["results"] == [
            {"agent_id": "researcher", "output": {"status": "ok"}}
        ]
        assert runner.calls == 2
        assert any(
            event.name == "agent.retrying"
            for event in service.events(execution_id)
        )


@pytest.mark.asyncio
async def test_api_rejects_non_positive_agent_timeout():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    async with AsyncClient(
        transport=ASGITransport(app=create_app(WorkflowExecutionService(RecordingRunner()), api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "Invalid timeout",
                "task": "Validate request",
                "agents": [{
                    "id": "agent",
                    "name": "Agent",
                    "instructions": "Work",
                    "timeout_seconds": 0,
                }],
            },
        )

    assert response.status_code == 422




def test_workflow_rejects_condition_referencing_later_agent():
    with pytest.raises(WorkflowValidationError, match="earlier agent"):
        WorkflowDefinition(
            name="Invalid conditional workflow",
            agents=(
                Agent(
                    "writer",
                    "Writer",
                    "Write",
                    condition=AgentCondition("reviewer", "approved", True),
                ),
                Agent("reviewer", "Reviewer", "Review"),
            ),
        )


def test_workflow_rejects_conditions_in_parallel_mode():
    with pytest.raises(WorkflowValidationError, match="sequential"):
        WorkflowDefinition(
            name="Parallel conditional workflow",
            mode="parallel",
            agents=(
                Agent("reviewer", "Reviewer", "Review"),
                Agent(
                    "writer",
                    "Writer",
                    "Write",
                    condition=AgentCondition("reviewer", "approved", True),
                ),
            ),
        )


@pytest.mark.asyncio
async def test_api_accepts_and_executes_agent_conditions():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class ConditionalRunner:
        async def run(self, agent, context):
            if agent.id == "reviewer":
                return AgentResult(agent.id, {"approved": True})
            return AgentResult(agent.id, "Approved report")

    service = WorkflowExecutionService(ConditionalRunner())
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "Conditional API workflow",
                "task": "Review then write",
                "agents": [
                    {"id": "reviewer", "name": "Reviewer", "instructions": "Review"},
                    {
                        "id": "writer",
                        "name": "Writer",
                        "instructions": "Write",
                        "condition": {
                            "source_agent_id": "reviewer",
                            "field_path": "approved",
                            "equals": True,
                        },
                    },
                ],
            },
        )
        assert response.status_code == 202
        execution_id = response.json()["execution_id"]

        for _ in range(50):
            status_response = await client.get(f"/workflows/runs/{execution_id}")
            if status_response.json()["status"] in {"completed", "failed"}:
                break
            await asyncio.sleep(0)

    assert status_response.json()["status"] == "completed"
    assert [item["agent_id"] for item in status_response.json()["results"]] == [
        "reviewer",
        "writer",
    ]



def test_graph_workflow_rejects_dependency_cycles():
    with pytest.raises(WorkflowValidationError, match="cycle"):
        WorkflowDefinition(
            name="Cyclic graph",
            mode="graph",
            agents=(
                Agent("first", "First", "Work", depends_on=("second",)),
                Agent("second", "Second", "Work", depends_on=("first",)),
            ),
        )


def test_graph_workflow_rejects_unknown_dependencies():
    with pytest.raises(WorkflowValidationError, match="unknown agents"):
        WorkflowDefinition(
            name="Unknown dependency",
            mode="graph",
            agents=(Agent("first", "First", "Work", depends_on=("missing",)),),
        )


@pytest.mark.asyncio
async def test_api_accepts_graph_workflow_dependencies():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    class GraphRunner:
        async def run(self, agent, context):
            if agent.id == "writer":
                assert set(context.state["agent_outputs"]) == {"research", "analysis"}
            return AgentResult(agent.id, agent.id)

    service = WorkflowExecutionService(GraphRunner())
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "Graph API",
                "task": "Build a report",
                "mode": "graph",
                "agents": [
                    {"id": "writer", "name": "Writer", "instructions": "Write", "depends_on": ["research", "analysis"]},
                    {"id": "research", "name": "Research", "instructions": "Research"},
                    {"id": "analysis", "name": "Analysis", "instructions": "Analyze"},
                ],
            },
        )
        assert response.status_code == 202
        execution_id = response.json()["execution_id"]

        for _ in range(50):
            status_response = await client.get(f"/workflows/runs/{execution_id}")
            if status_response.json()["status"] in {"completed", "failed"}:
                break
            await asyncio.sleep(0)

    assert status_response.json()["status"] == "completed"
    assert [item["agent_id"] for item in status_response.json()["results"]] == [
        "writer",
        "research",
        "analysis",
    ]



def test_parallel_workflow_rejects_dependencies():
    with pytest.raises(WorkflowValidationError, match="dependencies require"):
        WorkflowDefinition(
            name="Invalid parallel dependencies",
            mode="parallel",
            agents=(
                Agent("first", "First", "Work"),
                Agent("second", "Second", "Work", depends_on=("first",)),
            ),
        )


@pytest.mark.asyncio
async def test_api_returns_422_for_invalid_workflow_dependencies():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    async with AsyncClient(
        transport=ASGITransport(app=create_app(WorkflowExecutionService(RecordingRunner()), api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "Invalid graph",
                "task": "Validate graph",
                "mode": "graph",
                "agents": [
                    {
                        "id": "first",
                        "name": "First",
                        "instructions": "Work",
                        "depends_on": ["missing"],
                    }
                ],
            },
        )

    assert response.status_code == 422
    assert "unknown agents" in response.json()["detail"]


@pytest.mark.asyncio
async def test_service_limits_concurrent_agents():
    active = 0
    max_active = 0

    class ConcurrentRunner:
        async def run(self, agent, context):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            return AgentResult(agent.id, agent.id)

    service = WorkflowExecutionService(ConcurrentRunner())
    definition = WorkflowDefinition(
        name="Bounded parallel run",
        mode="parallel",
        max_concurrency=2,
        agents=tuple(
            Agent(f"agent-{index}", f"Agent {index}", "Work")
            for index in range(6)
        ),
    )
    execution_id = await service.start(definition, "Run bounded tasks")

    for _ in range(100):
        snapshot = service.get(execution_id)
        if snapshot.status in {"completed", "failed", "timed_out"}:
            break
        await asyncio.sleep(0.01)

    assert snapshot.status == "completed"
    assert max_active == 2
    assert len(snapshot.results) == 6


@pytest.mark.asyncio
async def test_service_marks_workflow_timed_out_and_cleans_up_agents():
    cancelled = asyncio.Event()

    class SlowRunner:
        async def run(self, agent, context):
            try:
                await asyncio.sleep(10)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    service = WorkflowExecutionService(SlowRunner())
    definition = WorkflowDefinition(
        name="Timed workflow",
        mode="parallel",
        timeout_seconds=0.03,
        agents=(
            Agent("first", "First", "Wait"),
            Agent("second", "Second", "Wait"),
        ),
    )
    execution_id = await service.start(definition, "Time out this workflow")

    for _ in range(100):
        snapshot = service.get(execution_id)
        if snapshot.status in {"completed", "failed", "timed_out"}:
            break
        await asyncio.sleep(0.01)

    assert snapshot.status == "timed_out"
    assert "timed out after 0.03 seconds" in snapshot.error
    assert cancelled.is_set()
    assert any(event.name == "workflow.timed_out" for event in service.events(execution_id))


def test_workflow_definition_validates_execution_limits():
    with pytest.raises(WorkflowValidationError, match="max_concurrency"):
        WorkflowDefinition(
            name="Invalid concurrency",
            agents=(Agent("a", "A", "Work"),),
            max_concurrency=0,
        )
    with pytest.raises(WorkflowValidationError, match="timeout_seconds"):
        WorkflowDefinition(
            name="Invalid timeout",
            agents=(Agent("a", "A", "Work"),),
            timeout_seconds=0,
        )


@pytest.mark.asyncio
async def test_api_accepts_workflow_execution_limits():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    service = WorkflowExecutionService(RecordingRunner())
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.post(
            "/workflows/runs",
            json={
                "name": "Bounded API workflow",
                "task": "Check execution settings",
                "mode": "parallel",
                "max_concurrency": 2,
                "timeout_seconds": 3,
                "agents": [
                    {"id": "one", "name": "One", "instructions": "Work"},
                    {"id": "two", "name": "Two", "instructions": "Work"},
                ],
            },
        )

    assert response.status_code == 202
    execution_id = response.json()["execution_id"]

    for _ in range(50):
        snapshot = service.get(execution_id)
        if snapshot.status == "completed":
            break
        await asyncio.sleep(0.01)

    persisted = service.repository.get_execution(execution_id)
    assert snapshot.status == "completed"
    assert persisted["definition"]["max_concurrency"] == 2
    assert persisted["definition"]["timeout_seconds"] == 3



@pytest.mark.asyncio
async def test_api_returns_persisted_workflow_event_history():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    service = WorkflowExecutionService(RecordingRunner())
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        started = await client.post(
            "/workflows/runs",
            json={
                "name": "Observable workflow",
                "task": "Check event history",
                "agents": [
                    {"id": "worker", "name": "Worker", "instructions": "Complete the task"}
                ],
            },
        )
        assert started.status_code == 202
        execution_id = started.json()["execution_id"]

        for _ in range(100):
            if service.get(execution_id).status == "completed":
                break
            await asyncio.sleep(0.01)

        response = await client.get(
            f"/workflows/runs/{execution_id}/events/history"
        )

    assert response.status_code == 200
    events = response.json()
    completed = next(event for event in events if event["name"] == "agent.completed")
    assert completed["agent_id"] == "worker"
    assert completed["data"]["duration_seconds"] >= 0
    assert any(event["name"] == "workflow.completed" for event in events)



@pytest.mark.asyncio
async def test_event_stream_does_not_duplicate_events_arriving_during_replay():
    entered_runner = asyncio.Event()
    release_runner = asyncio.Event()

    class GatedRunner:
        async def run(self, agent, context):
            entered_runner.set()
            await release_runner.wait()
            return AgentResult(agent.id, "done")

    service = WorkflowExecutionService(GatedRunner())
    definition = WorkflowDefinition(
        name="Stream race",
        agents=(Agent("worker", "Worker", "Wait"),),
    )
    execution_id = await service.start(definition, "Exercise stream replay")
    while not service.events(execution_id):
        await asyncio.sleep(0)

    stream = service.stream(execution_id)
    first_event = await anext(stream)
    assert first_event.name == "workflow.started"

    await entered_runner.wait()
    # The stream is paused after yielding the first replayed event. New events
    # must be delivered from the subscriber queue exactly once.
    release_runner.set()
    received = [first_event]
    async for event in stream:
        received.append(event)

    names = [event.name for event in received]
    assert names == [
        "workflow.started",
        "agent.started",
        "agent.completed",
        "workflow.completed",
    ]
    assert len(names) == len(set((event.name, event.agent_id) for event in received))



@pytest.mark.asyncio
async def test_service_global_concurrency_limit_applies_across_workflows():
    active = 0
    maximum = 0

    class ConcurrentRunner:
        async def run(self, agent, context):
            nonlocal active, maximum
            active += 1
            maximum = max(maximum, active)
            await asyncio.sleep(0.02)
            active -= 1
            return AgentResult(agent.id, "done")

    from engine.persistence import WorkflowRepository

    service = WorkflowExecutionService(
        ConcurrentRunner(),
        WorkflowRepository("sqlite:///:memory:"),
        max_concurrent_agents=2,
    )
    definition = WorkflowDefinition(
        name="Cross-run limit",
        mode="parallel",
        max_concurrency=10,
        agents=tuple(
            Agent(f"agent-{index}", f"Agent {index}", "Work")
            for index in range(4)
        ),
    )
    first_id = await service.start(definition, "First run")
    second_id = await service.start(definition, "Second run")

    for _ in range(100):
        if all(service.get(item).status == "completed" for item in (first_id, second_id)):
            break
        await asyncio.sleep(0.01)

    assert service.get(first_id).status == "completed"
    assert service.get(second_id).status == "completed"
    assert maximum == 2


def test_service_rejects_invalid_global_concurrency_limit():
    with pytest.raises(ValueError, match="max_concurrent_agents"):
        WorkflowExecutionService(RecordingRunner(), max_concurrent_agents=0)



@pytest.mark.asyncio
async def test_workflow_api_requires_authentication_and_enforces_owner_isolation():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    service = WorkflowExecutionService(RecordingRunner())
    keys = {
        "owner-key-with-more-than-thirty-two-characters": {
            "subject": "owner-a",
            "roles": ["user"],
        },
        "other-key-with-more-than-thirty-two-characters": {
            "subject": "owner-b",
            "roles": ["user"],
        },
    }
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=keys)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        no_auth = await client.post(
            "/workflows/runs",
            headers={"Authorization": ""},
            json={
                "name": "Private workflow",
                "task": "Run privately",
                "agents": [{"id": "worker", "name": "Worker", "instructions": "Work"}],
            },
        )
        owner_headers = {"Authorization": "Bearer owner-key-with-more-than-thirty-two-characters"}
        other_headers = {"Authorization": "Bearer other-key-with-more-than-thirty-two-characters"}
        started = await client.post(
            "/workflows/runs",
            headers=owner_headers,
            json={
                "name": "Private workflow",
                "task": "Run privately",
                "agents": [{"id": "worker", "name": "Worker", "instructions": "Work"}],
            },
        )
        assert started.status_code == 202
        execution_id = started.json()["execution_id"]

        owner_read = await client.get(
            f"/workflows/runs/{execution_id}", headers=owner_headers
        )
        other_read = await client.get(
            f"/workflows/runs/{execution_id}", headers=other_headers
        )
        other_cancel = await client.delete(
            f"/workflows/runs/{execution_id}", headers=other_headers
        )
        owner_history = await client.get(
            "/workflows/runs", headers=owner_headers
        )
        other_history = await client.get(
            "/workflows/runs", headers=other_headers
        )

    assert no_auth.status_code == 401
    assert owner_read.status_code == 200
    assert other_read.status_code == 404
    assert other_cancel.status_code == 404
    assert [item["execution_id"] for item in owner_history.json()] == [execution_id]
    assert other_history.json() == []



@pytest.mark.asyncio
async def test_workflow_versions_preserve_each_execution_definition(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'versions.db'}")
    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    first = WorkflowDefinition(
        name="Versioned pipeline",
        agents=(Agent("researcher", "Researcher", "Original instructions"),),
    )
    first_id = await service.start(first, "Run one")
    for _ in range(30):
        if service.get(first_id).status == "completed":
            break
        await asyncio.sleep(0)

    second = WorkflowDefinition(
        name="Versioned pipeline",
        agents=(Agent("researcher", "Researcher", "Updated instructions"),),
    )
    second_id = await service.start(second, "Run two")
    for _ in range(30):
        if service.get(second_id).status == "completed":
            break
        await asyncio.sleep(0)

    assert service.get(first_id).workflow_version == 1
    assert service.get(second_id).workflow_version == 2
    assert service.definition_for_execution(first_id)["agents"][0]["instructions"] == "Original instructions"
    assert service.definition_for_execution(second_id)["agents"][0]["instructions"] == "Updated instructions"
    assert [item["version"] for item in repository.list_definition_versions("Versioned pipeline")] == [2, 1]



@pytest.mark.asyncio
async def test_workflow_version_api_is_owner_scoped(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from engine.persistence import WorkflowRepository
    from services.api.app import create_app

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'version-api.db'}")
    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    keys = {
        "version-owner-a-key-is-longer-than-thirty-two-characters": {
            "subject": "version-owner-a", "roles": ["user"]
        },
        "version-owner-b-key-is-longer-than-thirty-two-characters": {
            "subject": "version-owner-b", "roles": ["user"]
        },
    }
    app = create_app(service, api_keys=keys)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        owner_a = {"Authorization": "Bearer version-owner-a-key-is-longer-than-thirty-two-characters"}
        owner_b = {"Authorization": "Bearer version-owner-b-key-is-longer-than-thirty-two-characters"}

        for headers, instructions in (
            (owner_a, "A's private definition"),
            (owner_b, "B's private definition"),
        ):
            response = await client.post(
                "/workflows/runs",
                headers=headers,
                json={
                    "name": "Shared name",
                    "task": "Run",
                    "agents": [{"id": "worker", "name": "Worker", "instructions": instructions}],
                },
            )
            assert response.status_code == 202

        a_versions = await client.get(
            "/workflows/definitions/Shared%20name/versions", headers=owner_a
        )
        b_versions = await client.get(
            "/workflows/definitions/Shared%20name/versions", headers=owner_b
        )
        a_detail = await client.get(
            "/workflows/definitions/Shared%20name/versions/1", headers=owner_a
        )
        b_cannot_read_a = await client.get(
            "/workflows/definitions/Shared%20name/versions/1", headers=owner_b
        )

    assert a_versions.status_code == 200
    assert [item["version"] for item in a_versions.json()] == [1]
    assert b_versions.status_code == 200
    assert [item["version"] for item in b_versions.json()] == [2]
    assert a_detail.status_code == 200
    assert a_detail.json()["definition"]["agents"][0]["instructions"] == "A's private definition"
    assert b_cannot_read_a.status_code == 404

@pytest.mark.asyncio
async def test_approval_resume_preserves_workflow_version(tmp_path):
    from engine.persistence import WorkflowRepository

    class ApprovalRunner:
        async def run(self, agent, context):
            if context.task == "wait for approval":
                await context.state["approval_handler"](
                    agent.id, "publish", {"document": "report"}
                )
            return AgentResult(agent.id, "published")

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'approval-version.db'}")
    service = WorkflowExecutionService(ApprovalRunner(), repository=repository)
    definition = WorkflowDefinition(
        name="Approval version history",
        agents=(Agent("publisher", "Publisher", "Publish the report"),),
    )

    first_id = await service.start(definition, "no approval required")
    for _ in range(100):
        if service.get(first_id).status == "completed":
            break
        await asyncio.sleep(0.005)
    assert service.get(first_id).workflow_version == 1

    second_id = await service.start(definition, "wait for approval")
    for _ in range(100):
        approvals = service.approvals(second_id) or ()
        if approvals and approvals[0].status == "pending":
            break
        await asyncio.sleep(0.005)
    assert service.get(second_id).status == "waiting_for_approval"

    approval = approvals[0]
    decided = await service.decide_approval(approval.approval_id, True, decided_by="reviewer")
    assert decided is not None
    assert service.get(second_id).workflow_version == 2
    assert repository.get_execution(second_id)["workflow_version"] == 2

    for _ in range(100):
        if service.get(second_id).status == "completed":
            break
        await asyncio.sleep(0.005)
    assert service.get(second_id).status == "completed"
    assert service.get(second_id).workflow_version == 2

@pytest.mark.asyncio
async def test_agent_checkpoints_are_persisted_before_workflow_completion(tmp_path):
    from engine.persistence import WorkflowRepository

    second_agent_started = asyncio.Event()
    finish_second_agent = asyncio.Event()

    class GatedRunner:
        async def run(self, agent, context):
            if agent.id == "second":
                second_agent_started.set()
                await finish_second_agent.wait()
            return AgentResult(agent.id, {"completed": agent.id}, {"total_tokens": 7})

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'checkpoints.db'}")
    service = WorkflowExecutionService(GatedRunner(), repository=repository)
    definition = WorkflowDefinition(
        name="Checkpointed workflow",
        agents=(
            Agent("first", "First", "Complete first"),
            Agent("second", "Second", "Wait before completing"),
        ),
    )

    execution_id = await service.start(definition, "Persist each completed agent")
    await asyncio.wait_for(second_agent_started.wait(), timeout=1)

    checkpoints = repository.get_agent_checkpoints(execution_id)
    assert [item["agent_id"] for item in checkpoints] == ["first"]
    assert checkpoints[0]["output"] == {"completed": "first"}
    assert checkpoints[0]["usage"] == {"total_tokens": 7}

    finish_second_agent.set()
    for _ in range(100):
        if service.get(execution_id).status == "completed":
            break
        await asyncio.sleep(0.005)

    assert service.get(execution_id).status == "completed"
    assert [item["agent_id"] for item in repository.get_agent_checkpoints(execution_id)] == [
        "first", "second"
    ]

@pytest.mark.asyncio
async def test_resume_interrupted_workflow_skips_checkpointed_agents(tmp_path):
    from engine.persistence import WorkflowRepository

    second_started = asyncio.Event()
    hold_second = asyncio.Event()

    class FirstProcessRunner:
        async def run(self, agent, context):
            if agent.id == "second":
                second_started.set()
                await hold_second.wait()
            return AgentResult(agent.id, {"agent": agent.id})

    class RecoveryRunner:
        def __init__(self):
            self.calls = []

        async def run(self, agent, context):
            self.calls.append((agent.id, context.state.get("previous_output")))
            return AgentResult(agent.id, {"agent": agent.id, "resumed": True})

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'resume.db'}")
    definition = WorkflowDefinition(
        name="Recoverable workflow",
        agents=(
            Agent("first", "First", "Finish first"),
            Agent("second", "Second", "Finish second"),
        ),
    )
    first_service = WorkflowExecutionService(FirstProcessRunner(), repository=repository)
    execution_id = await first_service.start(definition, "Resume after interruption", owner_id="owner-a")
    await asyncio.wait_for(second_started.wait(), timeout=1)

    first_record = first_service._executions[execution_id]
    first_record.task_handle.cancel()
    await asyncio.gather(first_record.task_handle, return_exceptions=True)
    interrupted = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=definition.name,
        workflow_version=first_record.snapshot.workflow_version,
        status="interrupted",
        task=first_record.snapshot.task,
        started_at=first_record.snapshot.started_at,
        finished_at=datetime.now(timezone.utc),
    )
    repository.save_execution(
        interrupted,
        first_service._definition_data(definition),
        owner_id="owner-a",
    )

    recovery_runner = RecoveryRunner()
    recovery_service = WorkflowExecutionService(recovery_runner, repository=repository)
    assert await recovery_service.resume(execution_id, owner_id="owner-a") is True

    for _ in range(100):
        snapshot = recovery_service.get(execution_id)
        if snapshot.status in {"completed", "failed"}:
            break
        await asyncio.sleep(0.005)

    snapshot = recovery_service.get(execution_id)
    assert snapshot.status == "completed"
    assert [result.agent_id for result in snapshot.results] == ["first", "second"]
    assert recovery_runner.calls == [("second", {"agent": "first"})]


@pytest.mark.asyncio
async def test_resume_skips_checkpointed_tool_agents_without_replaying_side_effects(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'unsafe-resume.db'}")
    definition = WorkflowDefinition(
        name="Tool workflow",
        agents=(Agent("writer", "Writer", "Write", tools=("publish",)),),
    )
    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    execution_id = await service.start(definition, "Run tool workflow", owner_id="owner-a")

    for _ in range(100):
        if service.get(execution_id).status == "completed":
            break
        await asyncio.sleep(0.005)

    completed = service.get(execution_id)
    for _ in range(100):
        if repository.get_execution_lease(execution_id) is None:
            break
        await asyncio.sleep(0.005)
    interrupted = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=completed.workflow_name,
        workflow_version=completed.workflow_version,
        status="interrupted",
        task=completed.task,
        started_at=completed.started_at,
        finished_at=datetime.now(timezone.utc),
        results=completed.results,
    )
    repository.save_execution(
        interrupted, service._definition_data(definition), owner_id="owner-a"
    )

    recovery_service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    assert await recovery_service.resume(execution_id, owner_id="owner-a") is True
    for _ in range(100):
        if recovery_service.get(execution_id).status in {"completed", "failed"}:
            break
        await asyncio.sleep(0.005)
    resumed = recovery_service.get(execution_id)
    assert resumed.status == "completed"
    assert resumed.results == completed.results


@pytest.mark.asyncio
async def test_resume_is_scoped_to_execution_owner(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'owner-resume.db'}")
    definition = WorkflowDefinition(
        name="Owned workflow",
        agents=(Agent("writer", "Writer", "Write"),),
    )
    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    execution_id = await service.start(definition, "Owner scoped", owner_id="owner-a")

    for _ in range(100):
        if service.get(execution_id).status == "completed":
            break
        await asyncio.sleep(0.005)

    completed = service.get(execution_id)
    interrupted = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=completed.workflow_name,
        workflow_version=completed.workflow_version,
        status="interrupted",
        task=completed.task,
        started_at=completed.started_at,
        finished_at=datetime.now(timezone.utc),
        results=completed.results,
    )
    repository.save_execution(
        interrupted, service._definition_data(definition), owner_id="owner-a"
    )

    recovery_service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    assert await recovery_service.resume(execution_id, owner_id="owner-b") is False
    assert recovery_service.get(execution_id).status == "interrupted"


@pytest.mark.asyncio
async def test_service_resumes_tool_agent_from_verified_saved_transcript(tmp_path):
    import json

    from engine.agents.llm_runner import LLMRunner
    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import arguments_fingerprint, invocation_idempotency_key

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'service-tool-resume.db'}")
    task = "Recover the saved research."
    definition = WorkflowDefinition(
        name="Tool recovery",
        agents=(
            Agent("researcher", "Researcher", "Use the lookup tool.", tools=("lookup",)),
        ),
    )
    execution_id = "service-tool-resume"
    started_at = datetime.now(timezone.utc)
    snapshot = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=definition.name,
        status="interrupted",
        task=task,
        started_at=started_at,
        finished_at=None,
    )
    repository.save_execution(
        snapshot,
        WorkflowExecutionService._definition_data(definition),
        owner_id="owner-1",
    )
    initial_message = {
        "role": "user",
        "content": (
            f"Task:\n{task}\n\n"
            "Previous workflow output:\nNo previous output.\n\n"
            "All completed agent outputs (JSON):\n{}"
        ),
    }
    arguments = {"query": "durable recovery"}
    assistant_message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "saved-lookup",
            "type": "function",
            "function": {
                "name": "lookup",
                "arguments": json.dumps(arguments),
            },
        }],
    }
    repository.append_agent_transcript_message(
        execution_id, "researcher", 0, 0, initial_message
    )
    repository.append_agent_transcript_message(
        execution_id, "researcher", 0, 1, assistant_message
    )
    prepared = repository.prepare_tool_invocation(
        execution_id,
        "researcher",
        0,
        "lookup",
        arguments_fingerprint(arguments),
        idempotency_key=invocation_idempotency_key(
            execution_id, "researcher", 0
        ),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    repository.complete_tool_invocation(
        prepared["invocation_id"], {"result": "recovered"}
    )
    repository.append_agent_transcript_message(
        execution_id,
        "researcher",
        0,
        2,
        {
            "role": "tool",
            "tool_call_id": "saved-lookup",
            "content": json.dumps({"result": "recovered"}),
        },
    )

    handler_calls = []

    class Provider:
        async def complete(self, *, messages, **kwargs):
            assert [item["role"] for item in messages] == ["user", "assistant", "tool"]
            return ProviderResponse(content="Workflow resumed safely.")

    registry = ToolRegistry()
    registry.register(
        Tool("lookup", "Look up information.", lambda query: handler_calls.append(query))
    )
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        Provider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    service = WorkflowExecutionService(runner, repository)

    assert await service.resume(execution_id, owner_id="owner-1") is True
    for _ in range(100):
        current = service.get(execution_id)
        if current.status in {"completed", "failed", "interrupted"}:
            break
        await asyncio.sleep(0)

    current = service.get(execution_id)
    assert current.status == "completed"
    assert current.results[0].output == "Workflow resumed safely."
    assert handler_calls == []
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_service_rejects_unsafe_tool_resume_without_changing_interrupted_status(tmp_path):
    from engine.agents.llm_runner import LLMRunner
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import arguments_fingerprint, invocation_idempotency_key

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'service-unsafe-resume.db'}")
    task = "Recover an uncertain operation."
    definition = WorkflowDefinition(
        name="Unsafe tool recovery",
        agents=(
            Agent("worker", "Worker", "Perform the operation.", tools=("perform",)),
        ),
    )
    execution_id = "service-unsafe-resume"
    snapshot = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=definition.name,
        status="interrupted",
        task=task,
        started_at=datetime.now(timezone.utc),
        finished_at=None,
    )
    repository.save_execution(
        snapshot,
        WorkflowExecutionService._definition_data(definition),
        owner_id="owner-1",
    )
    initial_message = {
        "role": "user",
        "content": (
            f"Task:\n{task}\n\n"
            "Previous workflow output:\nNo previous output.\n\n"
            "All completed agent outputs (JSON):\n{}"
        ),
    }
    repository.append_agent_transcript_message(
        execution_id, "worker", 0, 0, initial_message
    )
    repository.append_agent_transcript_message(
        execution_id,
        "worker",
        0,
        1,
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "uncertain-call",
                "type": "function",
                "function": {
                    "name": "perform",
                    "arguments": '{"value": "unknown"}',
                },
            }],
        },
    )
    prepared = repository.prepare_tool_invocation(
        execution_id,
        "worker",
        0,
        "perform",
        arguments_fingerprint({"value": "unknown"}),
        idempotency_key=invocation_idempotency_key(execution_id, "worker", 0),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])

    class Provider:
        async def complete(self, **kwargs):
            raise AssertionError("Unsafe resume must be rejected before execution.")

    registry = ToolRegistry()
    registry.register(Tool("perform", "Perform work.", lambda value: value))
    permissions = ToolPermissions(frozenset({"perform"}))
    runner = LLMRunner(
        Provider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    service = WorkflowExecutionService(runner, repository)

    with pytest.raises(ValueError, match="cannot be resumed safely"):
        await service.resume(execution_id, owner_id="owner-1")

    assert service.get(execution_id).status == "interrupted"
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_service_keeps_execution_interrupted_when_replay_input_mismatches(tmp_path):
    from engine.agents.llm_runner import LLMRunner
    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'service-mismatch.db'}")
    task = "Current saved task."
    definition = WorkflowDefinition(
        name="Transcript mismatch",
        agents=(Agent("worker", "Worker", "Perform.", tools=("perform",)),),
    )
    execution_id = "service-mismatch"
    snapshot = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=definition.name,
        status="interrupted",
        task=task,
        started_at=datetime.now(timezone.utc),
        finished_at=None,
    )
    repository.save_execution(
        snapshot,
        WorkflowExecutionService._definition_data(definition),
        owner_id="owner-1",
    )
    repository.append_agent_transcript_message(
        execution_id,
        "worker",
        0,
        0,
        {"role": "user", "content": "A different historical task."},
    )

    class Provider:
        async def complete(self, **kwargs):
            return ProviderResponse(content="Must not run.")

    registry = ToolRegistry()
    registry.register(Tool("perform", "Perform.", lambda: "done"))
    permissions = ToolPermissions(frozenset({"perform"}))
    runner = LLMRunner(
        Provider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    service = WorkflowExecutionService(runner, repository)

    assert await service.resume(execution_id, owner_id="owner-1") is True
    for _ in range(100):
        current = service.get(execution_id)
        if current.status == "interrupted":
            break
        await asyncio.sleep(0)

    current = service.get(execution_id)
    assert current.status == "interrupted"
    assert "does not match the current agent input" in current.error
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_tool_resume_requires_fresh_approval_after_pending_request_is_interrupted(tmp_path):
    import json
    from uuid import uuid4

    from engine.agents.llm_runner import LLMRunner
    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse, ProviderToolCall
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.approvals import ApprovalRequest
    from engine.tools.executor import arguments_fingerprint

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'fresh-approval-resume.db'}")
    task = "Publish after human review."
    definition = WorkflowDefinition(
        name="Approval recovery",
        agents=(
            Agent("publisher", "Publisher", "Publish only after approval.", tools=("publish",)),
        ),
    )
    execution_id = "fresh-approval-resume"
    now = datetime.now(timezone.utc)
    snapshot = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=definition.name,
        status="interrupted",
        task=task,
        started_at=now,
        finished_at=None,
    )
    repository.save_execution(
        snapshot,
        WorkflowExecutionService._definition_data(definition),
        owner_id="owner-1",
    )
    arguments = {"document_id": "doc-77"}
    initial_message = {
        "role": "user",
        "content": (
            f"Task:\n{task}\n\n"
            "Previous workflow output:\nNo previous output.\n\n"
            "All completed agent outputs (JSON):\n{}"
        ),
    }
    assistant_message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "publish-call",
            "type": "function",
            "function": {
                "name": "publish",
                "arguments": json.dumps(arguments),
            },
        }],
    }
    repository.append_agent_transcript_message(
        execution_id, "publisher", 0, 0, initial_message
    )
    repository.append_agent_transcript_message(
        execution_id, "publisher", 0, 1, assistant_message
    )
    old_approval = ApprovalRequest(
        approval_id=str(uuid4()),
        execution_id=execution_id,
        agent_id="publisher",
        tool_name="publish",
        arguments=arguments,
        status="pending",
        created_at=now,
        call_index=0,
        arguments_fingerprint=arguments_fingerprint(arguments),
    )
    repository.save_approval(old_approval)

    handler_calls = []

    class Provider:
        def __init__(self):
            self.round = 0

        async def complete(self, **kwargs):
            self.round += 1
            if self.round == 1:
                return ProviderResponse(content="Publication complete.")
            raise AssertionError("The saved tool call should continue from its transcript.")

    registry = ToolRegistry()
    registry.register(Tool(
        "publish",
        "Publish a document.",
        lambda document_id: handler_calls.append(document_id) or {"published": document_id},
        requires_approval=True,
    ))
    permissions = ToolPermissions(frozenset({"publish"}))
    runner = LLMRunner(
        Provider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    service = WorkflowExecutionService(runner, repository)

    assert await service.resume(execution_id, owner_id="owner-1") is True
    for _ in range(100):
        if service.get(execution_id).status == "waiting_for_approval":
            break
        await asyncio.sleep(0)

    approvals = service.approvals(execution_id)
    assert approvals is not None
    assert next(item for item in approvals if item.approval_id == old_approval.approval_id).status == "interrupted"
    pending = [item for item in approvals if item.status == "pending"]
    assert len(pending) == 1
    assert pending[0].approval_id != old_approval.approval_id
    assert handler_calls == []

    resolved = await service.decide_approval(
        pending[0].approval_id, True, decided_by="reviewer"
    )
    assert resolved is not None and resolved.status == "approved"
    for _ in range(100):
        if service.get(execution_id).status in {"completed", "failed"}:
            break
        await asyncio.sleep(0)

    current = service.get(execution_id)
    assert current.status == "completed"
    assert handler_calls == ["doc-77"]
    invocation = repository.list_tool_invocations(execution_id, "publisher")[0]
    assert invocation["approval_id"] == pending[0].approval_id
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_api_resumes_eligible_tool_workflow_with_owner_scoping(tmp_path):
    import json

    from httpx import ASGITransport, AsyncClient

    from engine.agents.llm_runner import LLMRunner
    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import arguments_fingerprint, invocation_idempotency_key
    from services.api.app import create_app

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'api-tool-resume.db'}")
    task = "Resume through the API."
    definition = WorkflowDefinition(
        name="API tool resume",
        agents=(Agent("researcher", "Researcher", "Use lookup.", tools=("lookup",)),),
    )
    execution_id = "api-tool-resume"
    snapshot = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=definition.name,
        status="interrupted",
        task=task,
        started_at=datetime.now(timezone.utc),
        finished_at=None,
    )
    repository.save_execution(
        snapshot,
        WorkflowExecutionService._definition_data(definition),
        owner_id="resume-owner",
    )
    arguments = {"query": "persistent replay"}
    initial_message = {
        "role": "user",
        "content": (
            f"Task:\n{task}\n\n"
            "Previous workflow output:\nNo previous output.\n\n"
            "All completed agent outputs (JSON):\n{}"
        ),
    }
    repository.append_agent_transcript_message(
        execution_id, "researcher", 0, 0, initial_message
    )
    repository.append_agent_transcript_message(
        execution_id,
        "researcher",
        0,
        1,
        {
            "role": "assistant",
            "content": None,
            "tool_calls": [{
                "id": "api-lookup-call",
                "type": "function",
                "function": {
                    "name": "lookup",
                    "arguments": json.dumps(arguments),
                },
            }],
        },
    )
    prepared = repository.prepare_tool_invocation(
        execution_id,
        "researcher",
        0,
        "lookup",
        arguments_fingerprint(arguments),
        idempotency_key=invocation_idempotency_key(
            execution_id, "researcher", 0
        ),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    repository.complete_tool_invocation(
        prepared["invocation_id"], {"result": "restored"}
    )
    repository.append_agent_transcript_message(
        execution_id,
        "researcher",
        0,
        2,
        {
            "role": "tool",
            "tool_call_id": "api-lookup-call",
            "content": json.dumps({"result": "restored"}),
        },
    )

    handler_calls = []

    class Provider:
        async def complete(self, *, messages, **kwargs):
            assert messages[-1]["role"] == "tool"
            return ProviderResponse(content="API recovery complete.")

    registry = ToolRegistry()
    registry.register(
        Tool("lookup", "Look up information.", lambda query: handler_calls.append(query))
    )
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        Provider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    service = WorkflowExecutionService(runner, repository)
    owner_key = "resume-owner-api-key-is-longer-than-thirty-two-characters"
    other_key = "other-owner-api-key-is-longer-than-thirty-two-characters"
    app = create_app(
        service,
        api_keys={
            owner_key: {"subject": "resume-owner", "roles": ["user"]},
            other_key: {"subject": "other-owner", "roles": ["user"]},
        },
    )

    async with AsyncClient(
        transport=ASGITransport(app=app),
        base_url="http://test",
    ) as client:
        denied = await client.post(
            f"/workflows/runs/{execution_id}/resume",
            headers={"Authorization": f"Bearer {other_key}"},
        )
        assert denied.status_code == 404

        response = await client.post(
            f"/workflows/runs/{execution_id}/resume",
            headers={"Authorization": f"Bearer {owner_key}"},
        )
        assert response.status_code == 202
        assert response.json() == {
            "execution_id": execution_id,
            "status": "queued",
        }

    for _ in range(100):
        current = service.get(execution_id)
        if current.status in {"completed", "failed", "interrupted"}:
            break
        await asyncio.sleep(0)

    current = service.get(execution_id)
    assert current.status == "completed"
    assert current.results[0].output == "API recovery complete."
    assert handler_calls == []
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_service_renews_execution_lease_while_agent_is_running(tmp_path):
    from datetime import timedelta
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'lease-heartbeat.db'}")
    entered = asyncio.Event()

    class WaitingRunner:
        async def run(self, agent, context):
            entered.set()
            await asyncio.Event().wait()

    service = WorkflowExecutionService(
        WaitingRunner(),
        repository,
        lease_ttl_seconds=1.0,
        lease_heartbeat_interval_seconds=0.1,
    )
    definition = WorkflowDefinition(
        name="Heartbeat",
        agents=(Agent("worker", "Worker", "Wait."),),
    )
    execution_id = await service.start(definition, "Wait for a heartbeat.")
    await asyncio.wait_for(entered.wait(), timeout=2)
    await asyncio.sleep(1.1)

    lease = repository.get_execution_lease(execution_id)
    assert lease is not None
    assert lease["worker_id"] == service.worker_id
    assert lease["expires_at"] > datetime.now(timezone.utc) + timedelta(seconds=0.3)

    assert await service.cancel(execution_id) is True
    assert repository.get_execution_lease(execution_id) is None
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_expired_worker_stops_when_another_service_takes_over(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'lease-takeover.db'}")
    entered = asyncio.Event()

    class WaitingRunner:
        async def run(self, agent, context):
            entered.set()
            await asyncio.Event().wait()

    class CompletedRunner:
        async def run(self, agent, context):
            return AgentResult(agent.id, "Completed by replacement worker.")

    definition = WorkflowDefinition(
        name="Lease takeover",
        agents=(Agent("worker", "Worker", "Do the work."),),
    )
    first_service = WorkflowExecutionService(
        WaitingRunner(),
        repository,
        lease_ttl_seconds=0.12,
        lease_heartbeat_interval_seconds=0.02,
    )
    execution_id = await first_service.start(definition, "Run once.")
    await asyncio.wait_for(entered.wait(), timeout=1)

    lease = repository.get_execution_lease(execution_id)
    assert lease is not None
    assert repository.release_execution_lease(execution_id, lease["worker_id"]) is True

    replacement_service = WorkflowExecutionService(
        CompletedRunner(),
        repository,
        lease_ttl_seconds=1,
        lease_heartbeat_interval_seconds=0.1,
    )
    assert replacement_service.get(execution_id).status == "interrupted"
    assert await replacement_service.resume(execution_id) is True

    for _ in range(200):
        if replacement_service.get(execution_id).status in {"completed", "failed"}:
            break
        await asyncio.sleep(0.005)

    assert replacement_service.get(execution_id).status == "completed"
    replacement_task = replacement_service._executions[execution_id].task_handle
    assert replacement_task is not None
    await asyncio.wait_for(replacement_task, timeout=1)

    for _ in range(100):
        if first_service._executions[execution_id].task_handle.done():
            break
        await asyncio.sleep(0.005)

    persisted = repository.get_execution(execution_id)
    assert persisted["status"] == "completed"
    assert repository.get_execution_lease(execution_id) is None
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_cancellation_from_another_service_process_reaches_worker(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'remote-cancel.db'}")
    entered = asyncio.Event()

    class WaitingRunner:
        async def run(self, agent, context):
            entered.set()
            await asyncio.Event().wait()

    first_service = WorkflowExecutionService(
        WaitingRunner(),
        repository,
        lease_ttl_seconds=1,
        lease_heartbeat_interval_seconds=0.02,
    )
    definition = WorkflowDefinition(
        name="Remote cancel",
        agents=(Agent("worker", "Worker", "Wait for cancellation."),),
    )
    execution_id = await first_service.start(definition, "Cancel remotely.")
    await asyncio.wait_for(entered.wait(), timeout=1)

    second_service = WorkflowExecutionService(
        WaitingRunner(),
        repository,
        lease_ttl_seconds=1,
        lease_heartbeat_interval_seconds=0.02,
    )
    assert second_service.get(execution_id).status == "running"
    assert await second_service.cancel(execution_id) is True

    for _ in range(100):
        if second_service.get(execution_id).status == "cancelled":
            break
        await asyncio.sleep(0.01)

    assert second_service.get(execution_id).status == "cancelled"
    worker_task = first_service._executions[execution_id].task_handle
    assert worker_task is not None
    await asyncio.wait_for(
        asyncio.gather(worker_task, return_exceptions=True), timeout=1
    )
    assert worker_task.done()
    assert repository.get_execution_lease(execution_id) is None
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_event_stream_from_another_service_process_receives_live_events(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'remote-event-stream.db'}")
    entered = asyncio.Event()
    release = asyncio.Event()

    class ControlledRunner:
        async def run(self, agent, context):
            entered.set()
            await release.wait()
            return AgentResult(agent.id, "Finished after stream attached.")

    first_service = WorkflowExecutionService(
        ControlledRunner(),
        repository,
        lease_ttl_seconds=1,
        lease_heartbeat_interval_seconds=0.02,
    )
    definition = WorkflowDefinition(
        name="Remote event stream",
        agents=(Agent("worker", "Worker", "Wait then finish."),),
    )
    execution_id = await first_service.start(definition, "Stream events.")
    await asyncio.wait_for(entered.wait(), timeout=1)

    second_service = WorkflowExecutionService(
        ControlledRunner(),
        repository,
        lease_ttl_seconds=1,
        lease_heartbeat_interval_seconds=0.02,
        event_poll_interval_seconds=0.01,
    )

    async def collect_events():
        return [
            event.name async for event in second_service.stream(execution_id)
        ]

    stream_task = asyncio.create_task(collect_events())
    await asyncio.sleep(0.04)
    release.set()
    event_names = await asyncio.wait_for(stream_task, timeout=2)

    assert "workflow.started" in event_names
    assert "agent.started" in event_names
    assert "agent.completed" in event_names
    assert "workflow.completed" in event_names
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_global_agent_limit_is_shared_across_service_processes(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'global-agent-slots.db'}")
    first_entered = asyncio.Event()
    release_first = asyncio.Event()
    second_entered = asyncio.Event()
    release_second = asyncio.Event()

    class FirstRunner:
        async def run(self, agent, context):
            first_entered.set()
            await release_first.wait()
            return AgentResult(agent.id, "first complete")

    class SecondRunner:
        async def run(self, agent, context):
            second_entered.set()
            await release_second.wait()
            return AgentResult(agent.id, "second complete")

    first_service = WorkflowExecutionService(
        FirstRunner(),
        repository,
        max_concurrent_agents=1,
        lease_ttl_seconds=1,
        lease_heartbeat_interval_seconds=0.02,
    )
    second_service = WorkflowExecutionService(
        SecondRunner(),
        repository,
        max_concurrent_agents=1,
        lease_ttl_seconds=1,
        lease_heartbeat_interval_seconds=0.02,
    )
    first_id = await first_service.start(
        WorkflowDefinition(
            name="First process",
            agents=(Agent("first", "First", "Hold the global slot."),),
        ),
        "Run first.",
    )
    await asyncio.wait_for(first_entered.wait(), timeout=1)

    second_id = await second_service.start(
        WorkflowDefinition(
            name="Second process",
            agents=(Agent("second", "Second", "Wait for the global slot."),),
        ),
        "Run second.",
    )
    await asyncio.sleep(0.1)
    assert not second_entered.is_set()
    active = [
        item for item in repository.list_agent_slots()
        if item["worker_id"] is not None
    ]
    assert len(active) == 1
    assert active[0]["execution_id"] == first_id

    release_first.set()
    await asyncio.wait_for(second_entered.wait(), timeout=1)
    release_second.set()
    for _ in range(200):
        if (
            first_service.get(first_id).status == "completed"
            and second_service.get(second_id).status == "completed"
        ):
            break
        await asyncio.sleep(0.005)

    assert first_service.get(first_id).status == "completed"
    assert second_service.get(second_id).status == "completed"
    assert all(item["worker_id"] is None for item in repository.list_agent_slots())
    repository.engine.dispose()


def test_service_rejects_different_cluster_agent_limits(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'different-agent-limits.db'}")
    WorkflowExecutionService(RecordingRunner(), repository, max_concurrent_agents=2)
    with pytest.raises(ValueError, match="same cluster-wide limit"):
        WorkflowExecutionService(
            RecordingRunner(), repository, max_concurrent_agents=3
        )
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_startup_recovery_automatically_resumes_safe_interrupted_runs(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'automatic-recovery.db'}")
    started_at = datetime.now(timezone.utc)
    execution_id = "recover-safe-run"
    definition = {
        "name": "Automatic recovery",
        "mode": "sequential",
        "agents": [{
            "id": "writer",
            "name": "Writer",
            "instructions": "Finish the report.",
            "tools": [],
            "depends_on": [],
            "max_retries": 0,
        }],
    }
    repository.save_execution(
        ExecutionSnapshot(
            execution_id=execution_id,
            workflow_name="Automatic recovery",
            status="interrupted",
            task="Finish the report",
            started_at=started_at,
            finished_at=started_at,
            error="Previous worker stopped.",
        ),
        definition,
        owner_id="recovery-owner",
    )

    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    report = await service.recover_interrupted_executions()

    assert report == {"resumed": [{"execution_id": execution_id}], "skipped": []}
    for _ in range(100):
        snapshot = service.get(execution_id)
        if snapshot.status in {"completed", "failed", "interrupted"}:
            break
        await asyncio.sleep(0.005)
    assert service.get(execution_id).status == "completed"
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_startup_recovery_leaves_unsafe_tool_workflows_interrupted(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'automatic-recovery-unsafe.db'}")
    started_at = datetime.now(timezone.utc)
    execution_id = "recover-unsafe-run"
    definition = {
        "name": "Unsafe automatic recovery",
        "mode": "sequential",
        "agents": [{
            "id": "publisher",
            "name": "Publisher",
            "instructions": "Publish the report.",
            "tools": ["publish"],
            "depends_on": [],
            "max_retries": 0,
        }],
    }
    repository.save_execution(
        ExecutionSnapshot(
            execution_id=execution_id,
            workflow_name="Unsafe automatic recovery",
            status="interrupted",
            task="Publish the report",
            started_at=started_at,
            finished_at=started_at,
            error="Previous worker stopped.",
        ),
        definition,
        owner_id="recovery-owner",
    )

    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    report = await service.recover_interrupted_executions()

    assert report["resumed"] == []
    assert report["skipped"][0]["execution_id"] == execution_id
    assert "does not support strict tool transcript recovery" in report["skipped"][0]["reason"]
    assert service.get(execution_id).status == "interrupted"
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_api_recovery_loop_waits_for_a_live_lease_to_expire(tmp_path):
    from engine.persistence import WorkflowRepository
    from services.api.app import create_app

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'late-lease-recovery.db'}")
    service = WorkflowExecutionService(
        RecordingRunner(),
        repository=repository,
        lease_ttl_seconds=0.15,
        lease_heartbeat_interval_seconds=0.03,
    )
    execution_id = "recover-after-lease-expiry"
    started_at = datetime.now(timezone.utc)
    definition = {
        "name": "Late lease recovery",
        "mode": "sequential",
        "agents": [{
            "id": "writer",
            "name": "Writer",
            "instructions": "Finish the report.",
            "tools": [],
            "depends_on": [],
            "max_retries": 0,
        }],
    }
    repository.save_execution(
        ExecutionSnapshot(
            execution_id=execution_id,
            workflow_name="Late lease recovery",
            status="running",
            task="Finish the report",
            started_at=started_at,
            finished_at=None,
        ),
        definition,
        owner_id="recovery-owner",
    )
    assert repository.acquire_execution_lease(
        execution_id, "previous-worker", 0.15
    )

    app = create_app(service, api_keys=TEST_API_KEYS)
    try:
        async with app.router.lifespan_context(app):
            for _ in range(100):
                snapshot = service.get(execution_id)
                if snapshot is not None and snapshot.status in {"completed", "failed", "interrupted"}:
                    break
                await asyncio.sleep(0.02)
            assert service.get(execution_id).status == "completed"
    finally:
        repository.engine.dispose()


@pytest.mark.asyncio
async def test_recovery_can_reclaim_interrupted_run_from_same_service(tmp_path):
    from engine.persistence import WorkflowRepository

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'same-service-recovery.db'}")
    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    execution_id = await service.start(
        WorkflowDefinition(
            name="Same service recovery",
            agents=(Agent("writer", "Writer", "Finish the report."),),
        ),
        "Finish the report",
        owner_id="recovery-owner",
    )
    for _ in range(100):
        if service.get(execution_id).status == "completed":
            break
        await asyncio.sleep(0.005)

    completed = service.get(execution_id)
    assert completed.status == "completed"
    record = service._executions[execution_id]
    if record.task_handle is not None:
        await asyncio.wait_for(record.task_handle, timeout=1)
    interrupted = ExecutionSnapshot(
        execution_id=execution_id,
        workflow_name=completed.workflow_name,
        workflow_version=completed.workflow_version,
        status="interrupted",
        task=completed.task,
        started_at=completed.started_at,
        finished_at=completed.finished_at,
        results=completed.results,
        error="Worker lease was lost after checkpointing.",
    )
    record.snapshot = interrupted
    repository.save_execution(
        interrupted,
        record.definition_data,
        owner_id="recovery-owner",
    )

    report = await service.recover_interrupted_executions()
    assert report == {"resumed": [{"execution_id": execution_id}], "skipped": []}
    for _ in range(100):
        if service.get(execution_id).status == "completed":
            break
        await asyncio.sleep(0.005)
    assert service.get(execution_id).status == "completed"
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_api_allows_configured_frontend_origin_and_authorization_preflight():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    app = create_app(
        WorkflowExecutionService(RecordingRunner()),
        api_keys=TEST_API_KEYS,
        cors_origins=["http://localhost:5173"],
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://api") as client:
        response = await client.options(
            "/workflows/runs",
            headers={
                "Origin": "http://localhost:5173",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert response.status_code == 200
        assert response.headers["access-control-allow-origin"] == "http://localhost:5173"
        assert "authorization" in response.headers["access-control-allow-headers"].lower()

        rejected = await client.options(
            "/workflows/runs",
            headers={
                "Origin": "https://untrusted.example",
                "Access-Control-Request-Method": "POST",
                "Access-Control-Request-Headers": "authorization,content-type",
            },
        )
        assert "access-control-allow-origin" not in rejected.headers


@pytest.mark.asyncio
async def test_api_persists_owner_scoped_workflow_definitions_and_versions(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from engine.persistence import WorkflowRepository
    from services.api.app import create_app

    second_key = "second-test-api-key-that-is-longer-than-32-characters"
    service = WorkflowExecutionService(
        RecordingRunner(),
        repository=WorkflowRepository(f"sqlite:///{tmp_path / 'definition-api.db'}"),
    )
    app = create_app(
        service,
        api_keys={
            **TEST_API_KEYS,
            second_key: {"subject": "another-user", "roles": ["user"]},
        },
    )
    definition = {
        "name": "Reusable research",
        "mode": "sequential",
        "agents": [
            {
                "id": "researcher",
                "name": "Researcher",
                "instructions": "Research the supplied topic.",
            }
        ],
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        owner_headers = {"Authorization": f"Bearer {TEST_API_KEY}"}
        other_headers = {"Authorization": f"Bearer {second_key}"}

        created = await client.post(
            "/workflows/definitions", json=definition, headers=owner_headers
        )
        assert created.status_code == 201
        assert created.json()["version"] == 1

        listed = await client.get("/workflows/definitions", headers=owner_headers)
        assert listed.status_code == 200
        assert [item["name"] for item in listed.json()] == ["Reusable research"]

        loaded = await client.get(
            "/workflows/definitions/Reusable%20research", headers=owner_headers
        )
        assert loaded.status_code == 200
        assert loaded.json()["definition"]["agents"][0]["id"] == "researcher"

        hidden = await client.get(
            "/workflows/definitions/Reusable%20research", headers=other_headers
        )
        assert hidden.status_code == 404

        updated_definition = {
            **definition,
            "agents": [
                {
                    "id": "researcher",
                    "name": "Researcher",
                    "instructions": "Research and cite the supplied topic.",
                }
            ],
        }
        updated = await client.put(
            "/workflows/definitions/Reusable%20research",
            json=updated_definition,
            headers=owner_headers,
        )
        assert updated.status_code == 200
        assert updated.json()["version"] == 2

        versions = await client.get(
            "/workflows/definitions/Reusable%20research/versions",
            headers=owner_headers,
        )
        assert versions.status_code == 200
        assert [item["version"] for item in versions.json()] == [2, 1]

        other_list = await client.get("/workflows/definitions", headers=other_headers)
        assert other_list.status_code == 200
        assert other_list.json() == []


@pytest.mark.asyncio
async def test_api_rejects_definition_name_mismatch_on_update():
    from httpx import ASGITransport, AsyncClient
    from services.api.app import create_app

    service = WorkflowExecutionService(RecordingRunner())
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.put(
            "/workflows/definitions/expected-name",
            json={
                "name": "different-name",
                "agents": [
                    {"id": "agent", "name": "Agent", "instructions": "Work"}
                ],
            },
        )
    assert response.status_code == 422

@pytest.mark.asyncio
async def test_workflow_definition_api_persists_canvas_metadata(tmp_path):
    from httpx import ASGITransport, AsyncClient
    from engine.persistence import WorkflowRepository
    from services.api.app import create_app

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'canvas-definition.db'}")
    service = WorkflowExecutionService(RecordingRunner(), repository=repository)
    api_key = "canvas-definition-owner-key-is-longer-than-thirty-two-characters"
    app = create_app(
        service,
        api_keys={api_key: {"subject": "canvas-owner", "roles": ["user"]}},
    )
    canvas = {
        "nodes": [
            {
                "id": "agent-one",
                "type": "workflow",
                "position": {"x": 120, "y": 240},
                "data": {"kind": "agent", "title": "Researcher"},
            }
        ],
        "edges": [{"id": "edge-one", "source": "start", "target": "agent-one"}],
    }
    headers = {"Authorization": f"Bearer {api_key}"}
    payload = {
        "name": "Canvas workflow",
        "mode": "graph",
        "agents": [
            {
                "id": "agent-one",
                "name": "Researcher",
                "instructions": "Research the topic.",
            }
        ],
        "canvas": canvas,
    }

    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        created = await client.post("/workflows/definitions", headers=headers, json=payload)
        loaded = await client.get("/workflows/definitions/Canvas%20workflow", headers=headers)

    assert created.status_code == 201
    assert created.json()["definition"]["canvas"] == canvas
    assert loaded.status_code == 200
    assert loaded.json()["definition"]["canvas"] == canvas

@pytest.mark.asyncio
async def test_tool_catalog_api_lists_only_globally_allowed_tools():
    from httpx import ASGITransport, AsyncClient
    from engine.tools import Tool, ToolPermissions, ToolRegistry
    from services.api.app import create_app

    registry = ToolRegistry()
    registry.register(
        Tool(
            name="lookup_record",
            description="Look up a record by identifier.",
            handler=lambda record_id: {"id": record_id},
            parameters={
                "type": "object",
                "properties": {"record_id": {"type": "string"}},
                "required": ["record_id"],
            },
            requires_approval=True,
        )
    )
    registry.register(
        Tool(
            name="internal_delete",
            description="Delete an internal record.",
            handler=lambda record_id: {"deleted": record_id},
        )
    )

    class CatalogRunner:
        tool_registry = registry
        permissions = ToolPermissions(frozenset({"lookup_record"}))

        async def run(self, agent, context):
            return AgentResult(agent.id, "done")

    service = WorkflowExecutionService(CatalogRunner())
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)),
        base_url="http://test",
        headers={"Authorization": f"Bearer {TEST_API_KEY}"},
    ) as client:
        response = await client.get("/tools")

    assert response.status_code == 200
    assert response.json() == [
        {
            "name": "lookup_record",
            "description": "Look up a record by identifier.",
            "parameters": {
                "type": "object",
                "properties": {"record_id": {"type": "string"}},
                "required": ["record_id"],
            },
            "requires_approval": True,
        }
    ]
