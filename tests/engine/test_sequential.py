import pytest

from engine.agents import Agent, AgentContext, AgentResult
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
