import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from engine.agents.base import AgentResult, AgentRunner
from engine.events import RuntimeEvent
from engine.execution import ParallelExecutor, SequentialExecutor
from engine.workflows.models import WorkflowDefinition, WorkflowMode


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


class WorkflowExecutionService:
    def __init__(self, runner: AgentRunner):
        self.runner = runner
        self._executions: dict[str, _Execution] = {}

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
        record.task_handle = asyncio.create_task(
            self._run(record, definition, task),
            name=f"workflow-{execution_id}",
        )
        return execution_id

    async def _publish(self, record: _Execution, event: RuntimeEvent) -> None:
        record.events.append(event)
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

        async def on_event(event: RuntimeEvent) -> None:
            await self._publish(record, event)

        executor_type = (
            ParallelExecutor
            if definition.mode == WorkflowMode.PARALLEL
            else SequentialExecutor
        )
        try:
            results = await executor_type(self.runner, on_event).run(task, definition.agents)
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                status="completed",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
                results=tuple(results),
            )
        except asyncio.CancelledError:
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                status="cancelled",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
            )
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
        finally:
            for queue in tuple(record.subscribers):
                await queue.put(None)

    def get(self, execution_id: str) -> ExecutionSnapshot | None:
        record = self._executions.get(execution_id)
        return record.snapshot if record else None

    def events(self, execution_id: str, after: int = 0) -> tuple[RuntimeEvent, ...] | None:
        record = self._executions.get(execution_id)
        if record is None:
            return None
        return tuple(record.events[after:])

    async def stream(self, execution_id: str):
        record = self._executions.get(execution_id)
        if record is None:
            return
        queue: asyncio.Queue[RuntimeEvent | None] = asyncio.Queue()
        record.subscribers.add(queue)
        try:
            for event in record.events:
                yield event
            if record.snapshot.status in {"completed", "failed", "cancelled"}:
                return
            while True:
                event = await queue.get()
                if event is None:
                    break
                yield event
        finally:
            record.subscribers.discard(queue)

    async def cancel(self, execution_id: str) -> bool:
        record = self._executions.get(execution_id)
        if record is None or record.task_handle is None:
            return False
        if record.task_handle.done():
            return False
        record.task_handle.cancel()
        await asyncio.gather(record.task_handle, return_exceptions=True)
        return True
