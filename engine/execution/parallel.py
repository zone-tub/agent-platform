import asyncio
from collections.abc import Sequence
from uuid import uuid4

from engine.agents.base import Agent, AgentContext, AgentResult, AgentRunner
from engine.execution.errors import AgentExecutionError, WorkflowValidationError
from engine.execution.sequential import EventHandler, SequentialExecutor


class ParallelExecutor(SequentialExecutor):
    def __init__(self, runner: AgentRunner, on_event: EventHandler | None = None):
        super().__init__(runner, on_event)

    async def run(self, task: str, agents: Sequence[Agent]) -> list[AgentResult]:
        if not task.strip():
            raise WorkflowValidationError("Task must not be empty.")
        if not agents:
            raise WorkflowValidationError("A workflow must contain at least one agent.")

        ids = [agent.id for agent in agents]
        if len(ids) != len(set(ids)):
            raise WorkflowValidationError("Agent IDs must be unique.")

        workflow_id = str(uuid4())
        initial_state: dict = {}
        await self._emit("workflow.started", workflow_id, task=task, agent_count=len(agents))

        async def execute(agent: Agent) -> AgentResult:
            context = AgentContext(task=task, state=dict(initial_state))
            await self._emit("agent.started", workflow_id, agent.id, name=agent.name)
            try:
                result = await self.runner.run(agent, context)
            except asyncio.CancelledError:
                await self._emit("agent.cancelled", workflow_id, agent.id)
                raise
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

            await self._emit("agent.completed", workflow_id, agent.id)
            return result

        tasks = [asyncio.create_task(execute(agent)) for agent in agents]
        try:
            done, pending = await asyncio.wait(
                tasks,
                return_when=asyncio.FIRST_EXCEPTION,
            )
            failure = next(
                (
                    task_item.exception()
                    for task_item in done
                    if not task_item.cancelled() and task_item.exception() is not None
                ),
                None,
            )
            if failure is not None:
                for task_item in pending:
                    task_item.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                raise failure

            if pending:
                await asyncio.gather(*pending)

            results = [task_item.result() for task_item in tasks]
        except asyncio.CancelledError:
            for task_item in tasks:
                if not task_item.done():
                    task_item.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._emit("workflow.cancelled", workflow_id)
            raise
        except Exception as exc:
            for task_item in tasks:
                if not task_item.done():
                    task_item.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._emit(
                "workflow.failed",
                workflow_id,
                error_type=type(exc).__name__,
                error=str(exc),
            )
            raise

        await self._emit("workflow.completed", workflow_id, result_count=len(results))
        return results
