from engine.agents.base import Agent, AgentContext, AgentResult
from engine.execution.sequential import SequentialExecutor


class EchoRunner:
    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        previous = context.state.get("previous_output", context.task)
        return AgentResult(agent_id=agent.id, output=f"{agent.name}: {previous}")


async def test_sequential_executor_passes_outputs_between_agents():
    events = []

    async def collect(event, payload):
        events.append((event, payload))

    agents = [
        Agent(id="researcher", name="Researcher", instructions="Gather facts."),
        Agent(id="writer", name="Writer", instructions="Write a summary."),
    ]
    executor = SequentialExecutor(EchoRunner(), on_event=collect)

    results = await executor.run("Explore agent orchestration", agents)

    assert [result.agent_id for result in results] == ["researcher", "writer"]
    assert results[-1].output == "Writer: Researcher: Explore agent orchestration"
    assert events[0][0] == "workflow.started"
    assert events[-1][0] == "workflow.completed"


async def test_empty_task_is_rejected():
    executor = SequentialExecutor(EchoRunner())

    try:
        await executor.run("  ", [Agent(id="a", name="A", instructions="")])
    except ValueError as exc:
        assert "task" in str(exc)
    else:
        raise AssertionError("Expected ValueError")
