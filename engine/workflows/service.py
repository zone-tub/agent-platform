import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from engine.agents.base import AgentResult, AgentRunner
from engine.events import RuntimeEvent
from engine.execution import GraphExecutor, ParallelExecutor, SequentialExecutor
from engine.workflows.models import WorkflowDefinition, WorkflowMode
from engine.persistence import WorkflowRepository


@dataclass(frozen=True, slots=True)
class ExecutionSnapshot:
    execution_id: str
    workflow_name: str
    status: str
    task: str
    started_at: datetime
    finished_at: datetime | None
    results: tuple[AgentResult, ...] = ()
    error: str | None = None


@dataclass(slots=True)
class _Execution:
    snapshot: ExecutionSnapshot
    events: list[RuntimeEvent] = field(default_factory=list)
    subscribers: set[asyncio.Queue[RuntimeEvent | None]] = field(default_factory=set)
    task_handle: asyncio.Task[None] | None = None


class _ConcurrencyLimitedRunner:
    def __init__(
        self,
        runner: AgentRunner,
        limit: int,
        global_semaphore: asyncio.Semaphore,
    ):
        self.runner = runner
        self.semaphore = asyncio.Semaphore(limit)
        self.global_semaphore = global_semaphore

    async def run(self, agent, context):
        async with self.global_semaphore:
            async with self.semaphore:
                return await self.runner.run(agent, context)


class WorkflowExecutionService:
    def __init__(
        self,
        runner: AgentRunner,
        repository: WorkflowRepository | None = None,
        *,
        max_concurrent_agents: int = 50,
    ):
        if isinstance(max_concurrent_agents, bool) or not isinstance(max_concurrent_agents, int) or max_concurrent_agents < 1:
            raise ValueError("max_concurrent_agents must be a positive integer.")
        self.runner = runner
        self.repository = repository or WorkflowRepository()
        self.max_concurrent_agents = max_concurrent_agents
        self._global_semaphore = asyncio.Semaphore(max_concurrent_agents)
        self._executions: dict[str, _Execution] = {}

    @staticmethod
    def _definition_data(definition: WorkflowDefinition) -> dict[str, Any]:
        return {
            "name": definition.name,
            "mode": definition.mode.value,
            "max_concurrency": definition.max_concurrency,
            "timeout_seconds": definition.timeout_seconds,
            "agents": [
                {
                    "id": agent.id,
                    "name": agent.name,
                    "instructions": agent.instructions,
                    "model": agent.model,
                    "tools": list(agent.tools),
                    "depends_on": list(agent.depends_on),
                    "max_retries": agent.max_retries,
                    "timeout_seconds": agent.timeout_seconds,
                    "condition": (
                        {
                            "source_agent_id": agent.condition.source_agent_id,
                            "field_path": agent.condition.field_path,
                            "equals": agent.condition.equals,
                        }
                        if agent.condition is not None else None
                    ),
                }
                for agent in definition.agents
            ],
        }

    @staticmethod
    def _snapshot_from_data(data: dict[str, Any]) -> ExecutionSnapshot:
        return ExecutionSnapshot(
            execution_id=data["execution_id"],
            workflow_name=data["workflow_name"],
            status=data["status"],
            task=data["task"],
            started_at=data["started_at"],
            finished_at=data["finished_at"],
            results=tuple(AgentResult(item["agent_id"], item["output"], item.get("usage")) for item in data["results"]),
            error=data["error"],
        )

    async def start(self, definition: WorkflowDefinition, task: str) -> str:
        if not task.strip():
            raise ValueError("Task must not be empty.")

        execution_id = str(uuid4())
        now = datetime.now(timezone.utc)
        snapshot = ExecutionSnapshot(
            execution_id=execution_id,
            workflow_name=definition.name,
            status="queued",
            task=task,
            started_at=now,
            finished_at=None,
        )
        record = _Execution(snapshot=snapshot)
        self._executions[execution_id] = record
        definition_data = self._definition_data(definition)
        self.repository.save_definition(definition.name, definition_data, now)
        self.repository.save_execution(snapshot, definition_data)
        record.task_handle = asyncio.create_task(
            self._run(record, definition, task),
            name=f"workflow-{execution_id}",
        )
        return execution_id

    async def _publish(self, record: _Execution, event: RuntimeEvent) -> None:
        record.events.append(event)
        self.repository.save_event(record.snapshot.execution_id, event)
        for queue in tuple(record.subscribers):
            await queue.put(event)

    async def _run(
        self,
        record: _Execution,
        definition: WorkflowDefinition,
        task: str,
    ) -> None:
        current = record.snapshot
        record.snapshot = ExecutionSnapshot(
            execution_id=current.execution_id,
            workflow_name=current.workflow_name,
            status="running",
            task=current.task,
            started_at=current.started_at,
            finished_at=None,
        )
        self.repository.save_execution(record.snapshot, self._definition_data(definition))

        async def on_event(event: RuntimeEvent) -> None:
            await self._publish(record, event)

        executor_type = (
            ParallelExecutor
            if definition.mode == WorkflowMode.PARALLEL
            else GraphExecutor
            if definition.mode == WorkflowMode.GRAPH
            else SequentialExecutor
        )
        limited_runner = _ConcurrencyLimitedRunner(
            self.runner,
            definition.max_concurrency,
            self._global_semaphore,
        )
        try:
            execution = executor_type(limited_runner, on_event).run(task, definition.agents)
            results = (
                await asyncio.wait_for(execution, timeout=definition.timeout_seconds)
                if definition.timeout_seconds is not None
                else await execution
            )
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                status="completed",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
                results=tuple(results),
            )
            self.repository.save_execution(record.snapshot, self._definition_data(definition))
        except asyncio.TimeoutError:
            timeout_message = f"Workflow timed out after {definition.timeout_seconds} seconds."
            await self._publish(
                record,
                RuntimeEvent(
                    name="workflow.timed_out",
                    workflow_id=current.execution_id,
                    data={"timeout_seconds": definition.timeout_seconds},
                ),
            )
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                status="timed_out",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
                error=timeout_message,
            )
            self.repository.save_execution(record.snapshot, self._definition_data(definition))
        except asyncio.CancelledError:
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                status="cancelled",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
            )
            self.repository.save_execution(record.snapshot, self._definition_data(definition))
            raise
        except Exception as exc:
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                status="failed",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
                error=str(exc),
            )
            self.repository.save_execution(record.snapshot, self._definition_data(definition))
        finally:
            for queue in tuple(record.subscribers):
                await queue.put(None)

    def get(self, execution_id: str) -> ExecutionSnapshot | None:
        record = self._executions.get(execution_id)
        if record:
            return record.snapshot
        persisted = self.repository.get_execution(execution_id)
        return self._snapshot_from_data(persisted) if persisted else None

    def events(self, execution_id: str, after: int = 0) -> tuple[RuntimeEvent, ...] | None:
        record = self._executions.get(execution_id)
        if record is not None:
            return tuple(record.events[after:])
        return self.repository.get_events(execution_id, after)

    async def stream(self, execution_id: str):
        record = self._executions.get(execution_id)
        if record is None:
            for event in self.repository.get_events(execution_id) or ():
                yield event
            return
        queue: asyncio.Queue[RuntimeEvent | None] = asyncio.Queue()
        record.subscribers.add(queue)
        try:
            # Snapshot after registering the subscriber. Events published after this
            # point are queued, so iterating the live list would yield them twice.
            replay_events = tuple(record.events)
            for event in replay_events:
                yield event
            if record.snapshot.status in {"completed", "failed", "cancelled", "timed_out"}:
                return
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
        finally:
            record.subscribers.discard(queue)

    def list_executions(self, limit: int = 50) -> list[dict[str, Any]]:
        return self.repository.list_executions(limit)

    async def cancel(self, execution_id: str) -> bool:
        record = self._executions.get(execution_id)
        if record is None or record.task_handle is None:
            return False
        if record.task_handle.done():
            return False
        record.task_handle.cancel()
        await asyncio.gather(record.task_handle, return_exceptions=True)
        return True
