"""Minimal sequential workflow executor."""
from collections.abc import Awaitable, Callable, Sequence

from engine.agents.base import Agent, AgentContext, AgentResult, AgentRunner

EventHandler = Callable[[str, dict], Awaitable[None]]


class SequentialExecutor:
    """Run agents in order, passing each output through shared workflow state."""

    def __init__(self, runner: AgentRunner, on_event: EventHandler | None = None):
        self.runner = runner
        self.on_event = on_event

    async def _emit(self, event: str, payload: dict) -> None:
        if self.on_event is not None:
            await self.on_event(event, payload)

    async def run(self, task: str, agents: Sequence[Agent]) -> list[AgentResult]:
        if not task.strip():
            raise ValueError("task must not be empty")
        if not agents:
            raise ValueError("workflow must contain at least one agent")

        context = AgentContext(task=task)
        results: list[AgentResult] = []
        await self._emit("workflow.started", {"task": task, "agent_count": len(agents)})

        try:
            for agent in agents:
                await self._emit("agent.started", {"agent_id": agent.id, "name": agent.name})
                result = await self.runner.run(agent, context)
                results.append(result)
                context.state[agent.id] = result.output
                context.state["previous_output"] = result.output
                await self._emit("agent.completed", {"agent_id": agent.id})
        except Exception as exc:
            await self._emit("workflow.failed", {"error": str(exc)})
            raise

        await self._emit("workflow.completed", {"result_count": len(results)})
        return results
