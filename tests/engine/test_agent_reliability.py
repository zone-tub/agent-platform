import asyncio

import pytest

from engine.agents import Agent, AgentContext, AgentResult
from engine.execution import ParallelExecutor, SequentialExecutor
from engine.execution.errors import AgentExecutionError, WorkflowValidationError


@pytest.mark.asyncio
async def test_sequential_agent_retries_then_succeeds_and_emits_retry_event():
    class FlakyRunner:
        def __init__(self):
            self.calls = 0

        async def run(self, agent, context):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("temporary provider failure")
            return AgentResult(agent.id, "recovered")

    events = []

    async def collect(event):
        events.append(event)

    runner = FlakyRunner()
    agent = Agent("worker", "Worker", "", max_retries=1)
    result = await SequentialExecutor(runner, collect).run("task", [agent])

    assert result[0].output == "recovered"
    assert runner.calls == 2
    assert [event.name for event in events].count("agent.retrying") == 1
    completed = next(event for event in events if event.name == "agent.completed")
    assert completed.data["attempts"] == 2


@pytest.mark.asyncio
async def test_sequential_agent_timeout_can_be_retried():
    class SlowOnceRunner:
        def __init__(self):
            self.calls = 0

        async def run(self, agent, context):
            self.calls += 1
            if self.calls == 1:
                await asyncio.sleep(0.05)
            return AgentResult(agent.id, "done")

    runner = SlowOnceRunner()
    agent = Agent("worker", "Worker", "", max_retries=1, timeout_seconds=0.01)
    results = await SequentialExecutor(runner).run("task", [agent])

    assert results[0].output == "done"
    assert runner.calls == 2


@pytest.mark.asyncio
async def test_agent_timeout_without_retries_fails_with_agent_id():
    class SlowRunner:
        async def run(self, agent, context):
            await asyncio.sleep(1)
            return AgentResult(agent.id, "late")

    agent = Agent("slow", "Slow", "", timeout_seconds=0.01)
    with pytest.raises(AgentExecutionError, match="slow"):
        await SequentialExecutor(SlowRunner()).run("task", [agent])


@pytest.mark.asyncio
async def test_parallel_agents_apply_independent_retry_policies():
    calls = {}

    class FlakyRunner:
        async def run(self, agent, context):
            calls[agent.id] = calls.get(agent.id, 0) + 1
            if calls[agent.id] == 1:
                raise RuntimeError("retry me")
            return AgentResult(agent.id, agent.id)

    agents = [
        Agent("one", "One", "", max_retries=1),
        Agent("two", "Two", "", max_retries=1),
    ]
    results = await ParallelExecutor(FlakyRunner()).run("task", agents)

    assert [result.output for result in results] == ["one", "two"]
    assert calls == {"one": 2, "two": 2}


def test_agent_reliability_settings_are_validated():
    with pytest.raises(WorkflowValidationError):
        Agent("bad-retries", "Bad", "", max_retries=-1)
    with pytest.raises(WorkflowValidationError):
        Agent("bad-timeout", "Bad", "", timeout_seconds=0)
