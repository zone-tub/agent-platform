import asyncio
from collections.abc import Sequence
from uuid import uuid4

from engine.agents.base import Agent, AgentContext, AgentResult, AgentRunner
from engine.execution.errors import WorkflowValidationError
from engine.execution.sequential import EventHandler, SequentialExecutor


class ParallelExecutor(SequentialExecutor):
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
        await self._emit("workflow.started", workflow_id, task=task, agent_count=len(agents))

        restored = {item.agent_id: item for item in completed_results}
        unknown = set(restored) - set(ids)
        if unknown:
            raise WorkflowValidationError(
                f"Checkpoint results reference unknown agents: {sorted(unknown)}."
            )

        async def execute(agent: Agent) -> AgentResult:
            return restored.get(agent.id) or await self._run_agent(
                agent, AgentContext(task=task), workflow_id
            )

        tasks = [
            asyncio.create_task(execute(agent))
            for agent in agents if agent.id not in restored
        ]
        try:
            done, pending = await asyncio.wait(tasks, return_when=asyncio.FIRST_EXCEPTION)
            failure = next((item.exception() for item in done if not item.cancelled() and item.exception() is not None), None)
            if failure is not None:
                for item in pending:
                    item.cancel()
                await asyncio.gather(*pending, return_exceptions=True)
                raise failure
            if pending:
                await asyncio.gather(*pending)
            results_by_id = dict(restored)
            for task in tasks:
                result = task.result()
                results_by_id[result.agent_id] = result
            results = [results_by_id[agent.id] for agent in agents]
        except asyncio.CancelledError:
            for item in tasks:
                if not item.done():
                    item.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._emit("workflow.cancelled", workflow_id)
            raise
        except Exception as exc:
            for item in tasks:
                if not item.done():
                    item.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            await self._emit("workflow.failed", workflow_id, error_type=type(exc).__name__, error=str(exc))
            raise
        await self._emit("workflow.completed", workflow_id, result_count=len(results))
        return results
