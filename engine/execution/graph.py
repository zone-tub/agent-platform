import asyncio
from collections.abc import Sequence
from uuid import uuid4

from engine.agents.base import Agent, AgentContext, AgentResult, AgentRunner
from engine.events import RuntimeEvent
from engine.execution.errors import WorkflowValidationError
from engine.execution.sequential import EventHandler, SequentialExecutor


class GraphExecutor(SequentialExecutor):
    """Execute dependency-ready agents in concurrent topological layers."""

    def __init__(self, runner: AgentRunner, on_event: EventHandler | None = None):
        super().__init__(runner, on_event)

    async def run(
        self, task: str, agents: Sequence[Agent],
        completed_results: Sequence[AgentResult] = (),
    ) -> list[AgentResult]:
        if not task.strip():
            raise WorkflowValidationError("Task must not be empty.")
        if not agents:
            raise WorkflowValidationError("A workflow must contain at least one agent.")
        ids = [agent.id for agent in agents]
        if len(ids) != len(set(ids)):
            raise WorkflowValidationError("Agent IDs must be unique.")

        workflow_id = str(uuid4())
        by_id = {agent.id: agent for agent in agents}
        restored = {item.agent_id: item for item in completed_results}
        unknown = set(restored) - set(ids)
        if unknown:
            raise WorkflowValidationError(
                f"Checkpoint results reference unknown agents: {sorted(unknown)}."
            )
        remaining = set(by_id) - set(restored)
        completed: set[str] = set(restored)
        outputs: dict[str, object] = {
            agent_id: result.output for agent_id, result in restored.items()
        }
        results: dict[str, AgentResult] = dict(restored)
        await self._emit("workflow.started", workflow_id, task=task, agent_count=len(agents))

        try:
            while remaining:
                ready = [
                    agent for agent in agents
                    if agent.id in remaining and set(agent.depends_on) <= completed
                ]
                if not ready:
                    raise WorkflowValidationError("Workflow dependencies contain a cycle or unresolved dependency.")

                async def execute(agent: Agent) -> tuple[str, AgentResult | None]:
                    state = dict(outputs)
                    state["agent_outputs"] = dict(outputs)
                    state["previous_output"] = next(reversed(outputs.values()), None)
                    context = AgentContext(task=task, state=state)
                    skipped_dependencies = [
                        dependency for dependency in agent.depends_on
                        if dependency not in outputs
                    ]
                    if skipped_dependencies:
                        await self._emit(
                            "agent.skipped",
                            workflow_id,
                            agent.id,
                            reason="dependency_skipped",
                            skipped_dependencies=skipped_dependencies,
                        )
                        return agent.id, None
                    if not self._condition_matches(agent, context):
                        await self._emit(
                            "agent.skipped",
                            workflow_id,
                            agent.id,
                            reason="condition_not_met",
                            condition_source=agent.condition.source_agent_id,
                        )
                        return agent.id, None
                    return agent.id, await self._run_agent(agent, context, workflow_id)

                layer_tasks = [asyncio.create_task(execute(agent)) for agent in ready]
                try:
                    layer_results = await asyncio.gather(*layer_tasks)
                except BaseException:
                    for layer_task in layer_tasks:
                        if not layer_task.done():
                            layer_task.cancel()
                    await asyncio.gather(*layer_tasks, return_exceptions=True)
                    raise

                for agent_id, result in layer_results:
                    if result is not None:
                        results[agent_id] = result
                        outputs[agent_id] = result.output
                    completed.add(agent_id)
                    remaining.remove(agent_id)

        except asyncio.CancelledError:
            await self._emit("workflow.cancelled", workflow_id)
            raise
        except Exception as exc:
            await self._emit("workflow.failed", workflow_id, error_type=type(exc).__name__, error=str(exc))
            raise

        ordered_results = [results[agent.id] for agent in agents if agent.id in results]
        await self._emit("workflow.completed", workflow_id, result_count=len(ordered_results))
        return ordered_results
