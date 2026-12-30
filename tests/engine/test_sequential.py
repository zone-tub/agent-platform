import pytest

from engine.agents import Agent, AgentCondition, AgentContext, AgentResult
from engine.execution import SequentialExecutor
from engine.execution.errors import AgentExecutionError, WorkflowValidationError


class EchoRunner:
    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        previous = context.state.get("previous_output", context.task)
        return AgentResult(agent_id=agent.id, output=f"{agent.name}: {previous}")


@pytest.mark.asyncio
async def test_agents_receive_previous_agent_output():
    events = []

    async def collect(event):
        events.append(event)

    agents = [
        Agent(id="researcher", name="Researcher", instructions="Gather facts."),
        Agent(id="writer", name="Writer", instructions="Write a summary."),
    ]
    executor = SequentialExecutor(EchoRunner(), on_event=collect)

    results = await executor.run("Explore orchestration", agents)

    assert results[-1].output == "Writer: Researcher: Explore orchestration"
    assert [event.name for event in events] == [
        "workflow.started",
        "agent.started",
        "agent.completed",
        "agent.started",
        "agent.completed",
        "workflow.completed",
    ]


@pytest.mark.asyncio
async def test_empty_task_is_rejected():
    executor = SequentialExecutor(EchoRunner())

    with pytest.raises(WorkflowValidationError):
        await executor.run(" ", [Agent(id="a", name="A", instructions="")])


@pytest.mark.asyncio
async def test_duplicate_agent_ids_are_rejected():
    executor = SequentialExecutor(EchoRunner())
    agents = [
        Agent(id="same", name="First", instructions=""),
        Agent(id="same", name="Second", instructions=""),
    ]

    with pytest.raises(WorkflowValidationError):
        await executor.run("task", agents)


@pytest.mark.asyncio
async def test_runner_errors_are_reported_with_agent_id():
    class BrokenRunner:
        async def run(self, agent, context):
            raise RuntimeError("provider unavailable")

    executor = SequentialExecutor(BrokenRunner())
    agent = Agent(id="researcher", name="Researcher", instructions="")

    with pytest.raises(AgentExecutionError, match="researcher"):
        await executor.run("task", [agent])


@pytest.mark.asyncio
async def test_sequential_executor_exposes_all_prior_outputs_to_later_agents():
    class ContextRunner:
        async def run(self, agent, context):
            if agent.id == "researcher":
                return AgentResult(agent.id, {"facts": ["A", "B"]})
            if agent.id == "analyst":
                assert context.state["agent_outputs"] == {
                    "researcher": {"facts": ["A", "B"]}
                }
                return AgentResult(agent.id, {"insight": "A and B are related"})
            assert context.state["agent_outputs"]["analyst"] == {
                "insight": "A and B are related"
            }
            return AgentResult(agent.id, "Final report")

    agents = [
        Agent("researcher", "Researcher", "Collect facts."),
        Agent("analyst", "Analyst", "Analyze all findings."),
        Agent("writer", "Writer", "Write the report."),
    ]
    results = await SequentialExecutor(ContextRunner()).run("Study a topic", agents)

    assert results[-1].output == "Final report"



@pytest.mark.asyncio
@pytest.mark.parametrize("approved, expected_agents", [(True, ["reviewer", "writer"]), (False, ["reviewer"])])
async def test_conditional_agent_runs_only_when_prior_output_matches(approved, expected_agents):
    events = []

    async def collect(event):
        events.append(event)

    class ReviewRunner:
        async def run(self, agent, context):
            if agent.id == "reviewer":
                return AgentResult(agent.id, {"review": {"approved": approved}})
            return AgentResult(agent.id, "Published report")

    agents = [
        Agent("reviewer", "Reviewer", "Review findings"),
        Agent(
            "writer",
            "Writer",
            "Write the approved report",
            condition=AgentCondition(
                source_agent_id="reviewer",
                field_path="review.approved",
                equals=True,
            ),
        ),
    ]
    results = await SequentialExecutor(ReviewRunner(), on_event=collect).run("Review a report", agents)

    assert [result.agent_id for result in results] == expected_agents
    if approved:
        assert results[-1].output == "Published report"
        assert not any(event.name == "agent.skipped" for event in events)
    else:
        skipped = [event for event in events if event.name == "agent.skipped"]
        assert len(skipped) == 1
        assert skipped[0].agent_id == "writer"
        assert skipped[0].data["reason"] == "condition_not_met"



@pytest.mark.asyncio
async def test_agent_events_include_execution_durations():
    events = []

    async def collect(event):
        events.append(event)

    class SlowRunner:
        async def run(self, agent, context):
            await pytest.importorskip("asyncio").sleep(0.01)
            return AgentResult(agent.id, "done")

    await SequentialExecutor(SlowRunner(), on_event=collect).run(
        "Measure execution",
        [Agent("measured", "Measured", "Work")],
    )

    completed = next(event for event in events if event.name == "agent.completed")
    assert completed.data["attempts"] == 1
    assert completed.data["duration_seconds"] >= 0.01
    assert completed.data["attempt_duration_seconds"] >= 0.01


@pytest.mark.asyncio
async def test_retry_events_include_attempt_and_total_durations():
    events = []

    async def collect(event):
        events.append(event)

    class RetryRunner:
        def __init__(self):
            self.calls = 0

        async def run(self, agent, context):
            self.calls += 1
            if self.calls == 1:
                raise RuntimeError("temporary failure")
            return AgentResult(agent.id, "recovered")

    agent = Agent("retry", "Retry", "Work", max_retries=1)
    results = await SequentialExecutor(RetryRunner(), on_event=collect).run("Retry task", [agent])

    retry_event = next(event for event in events if event.name == "agent.retrying")
    completed = next(event for event in events if event.name == "agent.completed")
    assert results[0].output == "recovered"
    assert retry_event.data["attempt"] == 1
    assert retry_event.data["attempt_duration_seconds"] >= 0
    assert retry_event.data["duration_seconds"] >= retry_event.data["attempt_duration_seconds"]
    assert completed.data["attempts"] == 2
    assert completed.data["duration_seconds"] >= retry_event.data["duration_seconds"]
