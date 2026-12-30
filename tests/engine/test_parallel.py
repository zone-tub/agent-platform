import asyncio

import pytest

from engine.agents import Agent, AgentContext, AgentResult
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
