import asyncio

import pytest

from engine.agents import Agent, AgentCondition, AgentContext, AgentResult
from engine.execution import GraphExecutor
from engine.execution import ParallelExecutor
from engine.execution.errors import AgentExecutionError


class TimedRunner:
    def __init__(self):
        self.started = set()

    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        self.started.add(agent.id)
        await asyncio.sleep(0.03)
        return AgentResult(agent_id=agent.id, output=agent.name)


@pytest.mark.asyncio
async def test_parallel_executor_runs_agents_concurrently():
    runner = TimedRunner()
    agents = [
        Agent(id="research", name="Research", instructions=""),
        Agent(id="analysis", name="Analysis", instructions=""),
        Agent(id="writing", name="Writing", instructions=""),
    ]
    executor = ParallelExecutor(runner)

    results = await executor.run("Prepare a report", agents)

    assert runner.started == {"research", "analysis", "writing"}
    assert [result.agent_id for result in results] == ["research", "analysis", "writing"]


@pytest.mark.asyncio
async def test_parallel_executor_cancels_remaining_agents_after_failure():
    cancelled = asyncio.Event()
    slow_started = asyncio.Event()

    class FailingRunner:
        async def run(self, agent, context):
            if agent.id == "broken":
                await slow_started.wait()
                raise RuntimeError("failed")
            slow_started.set()
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    agents = [
        Agent(id="broken", name="Broken", instructions=""),
        Agent(id="slow", name="Slow", instructions=""),
    ]
    executor = ParallelExecutor(FailingRunner())

    with pytest.raises(AgentExecutionError):
        await executor.run("task", agents)

    assert cancelled.is_set()


@pytest.mark.asyncio
async def test_external_cancellation_stops_parallel_workflow():
    cancelled = asyncio.Event()
    started = asyncio.Event()

    class SlowRunner:
        async def run(self, agent, context):
            started.set()
            try:
                await asyncio.sleep(5)
            except asyncio.CancelledError:
                cancelled.set()
                raise

    executor = ParallelExecutor(SlowRunner())
    agents = [Agent(id="one", name="One", instructions="")]

    task = asyncio.create_task(executor.run("task", agents))
    await started.wait()
    task.cancel()

    with pytest.raises(asyncio.CancelledError):
        await task

    assert cancelled.is_set()



@pytest.mark.asyncio
async def test_graph_executor_runs_independent_agents_concurrently_then_dependents():
    active = 0
    max_active = 0
    completed = []

    class GraphRunner:
        async def run(self, agent, context):
            nonlocal active, max_active
            active += 1
            max_active = max(max_active, active)
            await asyncio.sleep(0.02)
            active -= 1
            completed.append(agent.id)
            if agent.id == "writer":
                assert set(context.state["agent_outputs"]) == {"research", "analysis"}
                assert context.state["research"] == {"agent": "research"}
                assert context.state["analysis"] == {"agent": "analysis"}
            return AgentResult(agent.id, {"agent": agent.id})

    agents = [
        Agent("research", "Research", "Gather facts"),
        Agent("analysis", "Analysis", "Analyze facts"),
        Agent("writer", "Writer", "Write report", depends_on=("research", "analysis")),
    ]
    results = await GraphExecutor(GraphRunner()).run("Prepare a report", agents)

    assert max_active == 2
    assert set(completed[:2]) == {"research", "analysis"}
    assert completed[2] == "writer"
    assert [result.agent_id for result in results] == ["research", "analysis", "writer"]


@pytest.mark.asyncio
async def test_graph_executor_skips_condition_when_dependency_output_does_not_match():
    events = []

    async def collect(event):
        events.append(event)

    class Runner:
        async def run(self, agent, context):
            return AgentResult(agent.id, {"approved": False})

    agents = [
        Agent("reviewer", "Reviewer", "Review"),
        Agent(
            "writer",
            "Writer",
            "Write only if approved",
            depends_on=("reviewer",),
            condition=AgentCondition("reviewer", "approved", True),
        ),
    ]
    results = await GraphExecutor(Runner(), collect).run("Review", agents)

    assert [result.agent_id for result in results] == ["reviewer"]
    assert any(event.name == "agent.skipped" and event.agent_id == "writer" for event in events)


@pytest.mark.asyncio
async def test_graph_executor_skips_downstream_agents_when_dependency_was_skipped():
    events = []

    async def collect(event):
        events.append(event)

    class Runner:
        async def run(self, agent, context):
            if agent.id == "reviewer":
                return AgentResult(agent.id, {"approved": False})
            raise AssertionError(f"{agent.id} should not execute without its dependency output")

    agents = [
        Agent("reviewer", "Reviewer", "Review"),
        Agent(
            "writer",
            "Writer",
            "Write after review",
            depends_on=("reviewer",),
            condition=AgentCondition("reviewer", "approved", True),
        ),
        Agent(
            "publisher",
            "Publisher",
            "Publish the report",
            depends_on=("writer",),
        ),
    ]
    results = await GraphExecutor(Runner(), collect).run("Review and publish", agents)

    assert [result.agent_id for result in results] == ["reviewer"]
    skipped = {
        event.agent_id: event.data
        for event in events
        if event.name == "agent.skipped"
    }
    assert skipped["writer"]["reason"] == "condition_not_met"
    assert skipped["publisher"]["reason"] == "dependency_skipped"
    assert skipped["publisher"]["skipped_dependencies"] == ["writer"]
