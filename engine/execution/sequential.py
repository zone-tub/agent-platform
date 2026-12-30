import asyncio
from time import perf_counter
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

    async def _emit(self, event_name: str, workflow_id: str, agent_id: str | None = None, **data: object) -> None:
        if self.on_event is not None:
            await self.on_event(RuntimeEvent(name=event_name, workflow_id=workflow_id, agent_id=agent_id, data=dict(data)))

    @staticmethod
    def _condition_matches(agent: Agent, context: AgentContext) -> bool:
        condition = agent.condition
        if condition is None:
            return True
        outputs = context.state.get("agent_outputs", {})
        value = outputs.get(condition.source_agent_id) if isinstance(outputs, dict) else None
        for part in condition.field_path.split("."):
            if not isinstance(value, dict) or part not in value:
                return False
            value = value[part]
        return value == condition.equals

    async def _run_agent(self, agent: Agent, context: AgentContext, workflow_id: str) -> AgentResult:
        agent_started = perf_counter()
        await self._emit("agent.started", workflow_id, agent.id, name=agent.name)
        for attempt in range(agent.max_retries + 1):
            attempt_started = perf_counter()
            try:
                context.state["_agent_attempt"] = attempt
                operation = self.runner.run(agent, context)
                result = await asyncio.wait_for(operation, timeout=agent.timeout_seconds) if agent.timeout_seconds is not None else await operation
                if result.agent_id != agent.id:
                    raise AgentExecutionError(agent.id, f"Runner returned result for {result.agent_id!r}.")
                await self._emit(
                    "agent.completed", workflow_id, agent.id,
                    attempts=attempt + 1,
                    attempt_duration_seconds=perf_counter() - attempt_started,
                    duration_seconds=perf_counter() - agent_started,
                    **({"usage": result.usage} if result.usage is not None else {}),
                )
                return result
            except asyncio.CancelledError:
                await self._emit(
                    "agent.cancelled", workflow_id, agent.id,
                    attempt=attempt + 1,
                    duration_seconds=perf_counter() - agent_started,
                )
                raise
            except Exception as exc:
                attempt_duration = perf_counter() - attempt_started
                if attempt < agent.max_retries:
                    await self._emit(
                        "agent.retrying", workflow_id, agent.id,
                        attempt=attempt + 1, next_attempt=attempt + 2,
                        attempt_duration_seconds=attempt_duration,
                        duration_seconds=perf_counter() - agent_started,
                        error_type=type(exc).__name__, error=str(exc),
                    )
                    continue
                await self._emit(
                    "agent.failed", workflow_id, agent.id,
                    attempts=attempt + 1,
                    attempt_duration_seconds=attempt_duration,
                    duration_seconds=perf_counter() - agent_started,
                    error_type=type(exc).__name__, error=str(exc),
                )
                if isinstance(exc, AgentExecutionError):
                    raise
                raise AgentExecutionError(agent.id, str(exc)) from exc
        raise RuntimeError("Unreachable agent retry state.")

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
        context = AgentContext(task=task)
        results: list[AgentResult] = []
        restored = {item.agent_id: item for item in completed_results}
        unknown = set(restored) - set(ids)
        if unknown:
            raise WorkflowValidationError(
                f"Checkpoint results reference unknown agents: {sorted(unknown)}."
            )
        await self._emit("workflow.started", workflow_id, task=task, agent_count=len(agents))
        try:
            for agent in agents:
                result = restored.get(agent.id)
                if result is None:
                    if not self._condition_matches(agent, context):
                        await self._emit(
                            "agent.skipped",
                            workflow_id,
                            agent.id,
                            reason="condition_not_met",
                            condition_source=agent.condition.source_agent_id,
                        )
                        continue
                    result = await self._run_agent(agent, context, workflow_id)
                results.append(result)
                context.state[agent.id] = result.output
                outputs = context.state.setdefault("agent_outputs", {})
                outputs[agent.id] = result.output
                context.state["previous_output"] = result.output
        except asyncio.CancelledError:
            await self._emit("workflow.cancelled", workflow_id)
            raise
        except Exception as exc:
            await self._emit("workflow.failed", workflow_id, error_type=type(exc).__name__, error=str(exc))
            raise
        await self._emit("workflow.completed", workflow_id, result_count=len(results))
        return results
