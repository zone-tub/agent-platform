from collections.abc import Awaitable, Callable, Sequence
from uuid import uuid4

from engine.agents.base import Agent, AgentContext, AgentResult, AgentRunner
from engine.events import RuntimeEvent
from engine.execution.errors import AgentExecutionError, WorkflowValidationError

EventHandler = Callable[[RuntimeEvent], Awaitable[None]]


class SequentialExecutor:
    def __init__(self, runner: AgentRunner, on_event: EventHandler | None = None):
        self.runner = runner
        self.on_event = on_event

    async def _emit(
        self,
        event_name: str,
        workflow_id: str,
        agent_id: str | None = None,
        **data: object,
    ) -> None:
        if self.on_event is not None:
            await self.on_event(
                RuntimeEvent(
                    name=event_name,
                    workflow_id=workflow_id,
                    agent_id=agent_id,
                    data=dict(data),
                )
            )

    async def run(self, task: str, agents: Sequence[Agent]) -> list[AgentResult]:
        if not task.strip():
            raise WorkflowValidationError("Task must not be empty.")
        if not agents:
            raise WorkflowValidationError("A workflow must contain at least one agent.")

        ids = [agent.id for agent in agents]
        if len(ids) != len(set(ids)):
            raise WorkflowValidationError("Agent IDs must be unique.")

        workflow_id = str(uuid4())
        context = AgentContext(task=task)
        results: list[AgentResult] = []

        await self._emit("workflow.started", workflow_id, task=task, agent_count=len(agents))

        try:
            for agent in agents:
                await self._emit("agent.started", workflow_id, agent.id, name=agent.name)
                try:
                    result = await self.runner.run(agent, context)
                except Exception as exc:
                    await self._emit(
                        "agent.failed",
                        workflow_id,
                        agent.id,
                        error_type=type(exc).__name__,
                        error=str(exc),
                    )
                    raise AgentExecutionError(agent.id, str(exc)) from exc

                if result.agent_id != agent.id:
                    raise AgentExecutionError(
                        agent.id,
                        f"Runner returned result for {result.agent_id!r}.",
                    )

                results.append(result)
                context.state[agent.id] = result.output
                outputs = context.state.setdefault("agent_outputs", {})
                outputs[agent.id] = result.output
                context.state["previous_output"] = result.output
                await self._emit("agent.completed", workflow_id, agent.id)

        except Exception as exc:
            await self._emit(
                "workflow.failed",
                workflow_id,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            raise

        await self._emit("workflow.completed", workflow_id, result_count=len(results))
        return results
