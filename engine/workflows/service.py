import asyncio
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any
from uuid import uuid4

from engine.agents.base import Agent, AgentCondition, AgentResult, AgentRunner
from engine.events import RuntimeEvent
from engine.execution import GraphExecutor, ParallelExecutor, SequentialExecutor
from engine.workflows.models import WorkflowDefinition, WorkflowMode
from engine.persistence import WorkflowRepository
from engine.tools.approvals import ApprovalManager, ApprovalRequest
from engine.tools.executor import ToolInvocationRecoveryError, arguments_fingerprint
from engine.agents.llm_runner import ToolTranscriptRecoveryError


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
    workflow_version: int = 1


@dataclass(slots=True)
class _Execution:
    snapshot: ExecutionSnapshot
    events: list[RuntimeEvent] = field(default_factory=list)
    subscribers: set[asyncio.Queue[RuntimeEvent | None]] = field(default_factory=set)
    task_handle: asyncio.Task[None] | None = None
    definition_data: dict[str, Any] = field(default_factory=dict)
    owner_id: str | None = None
    resume_tool_agents: frozenset[str] = frozenset()
    lease_worker_id: str | None = None
    lease_lost: bool = False
    cancel_requested: bool = False


class _ConcurrencyLimitedRunner:
    def __init__(
        self,
        runner: AgentRunner,
        limit: int,
        global_semaphore: asyncio.Semaphore,
        approval_handler,
        checkpoint_handler,
        invocation_repository,
        execution_id: str,
        resume_tool_agents: frozenset[str] = frozenset(),
        lease_worker_id: str | None = None,
        lease_ttl_seconds: float = 60.0,
    ):
        self.runner = runner
        self.semaphore = asyncio.Semaphore(limit)
        self.global_semaphore = global_semaphore
        self.approval_handler = approval_handler
        self.checkpoint_handler = checkpoint_handler
        self.invocation_repository = invocation_repository
        self.execution_id = execution_id
        self.resume_tool_agents = resume_tool_agents
        self.lease_worker_id = lease_worker_id
        self.lease_ttl_seconds = lease_ttl_seconds

    async def run(self, agent, context):
        async with self.global_semaphore:
            async with self.semaphore:
                slot_number = None
                while slot_number is None:
                    slot_number = self.invocation_repository.acquire_agent_slot(
                        self.execution_id,
                        agent.id,
                        self.lease_worker_id,
                        self.lease_ttl_seconds,
                    )
                    if slot_number is None:
                        await asyncio.sleep(0.05)
                try:
                    context.state["approval_handler"] = self.approval_handler
                    context.state["tool_invocation_repository"] = self.invocation_repository
                    context.state["execution_id"] = self.execution_id
                    context.state["execution_lease_worker_id"] = self.lease_worker_id
                    if agent.id in self.resume_tool_agents:
                        context.state["resume_tool_transcript"] = True
                        context.state["resume_agent_attempt"] = 0
                    result = await self.runner.run(agent, context)
                    # Do not checkpoint a malformed result; the executor will report it.
                    if result.agent_id == agent.id:
                        self.checkpoint_handler(result)
                    return result
                finally:
                    self.invocation_repository.release_agent_slot(
                        slot_number, self.lease_worker_id
                    )


class WorkflowExecutionService:
    def __init__(
        self,
        runner: AgentRunner,
        repository: WorkflowRepository | None = None,
        *,
        max_concurrent_agents: int = 50,
        approval_manager: ApprovalManager | None = None,
        lease_ttl_seconds: float = 60.0,
        lease_heartbeat_interval_seconds: float = 10.0,
        event_poll_interval_seconds: float = 0.1,
    ):
        if isinstance(max_concurrent_agents, bool) or not isinstance(max_concurrent_agents, int) or max_concurrent_agents < 1:
            raise ValueError("max_concurrent_agents must be a positive integer.")
        self.runner = runner
        if lease_ttl_seconds <= 0 or lease_heartbeat_interval_seconds <= 0:
            raise ValueError("Execution lease timings must be positive.")
        if lease_heartbeat_interval_seconds >= lease_ttl_seconds:
            raise ValueError("Lease heartbeat interval must be shorter than lease TTL.")
        if event_poll_interval_seconds <= 0:
            raise ValueError("event_poll_interval_seconds must be positive.")
        self.repository = repository or WorkflowRepository()
        self.worker_id = str(uuid4())
        self.lease_ttl_seconds = lease_ttl_seconds
        self.lease_heartbeat_interval_seconds = lease_heartbeat_interval_seconds
        self.event_poll_interval_seconds = event_poll_interval_seconds
        # A new service only interrupts executions whose worker lease is absent or expired.
        self.repository.interrupt_incomplete_executions()
        self.max_concurrent_agents = max_concurrent_agents
        self.repository.ensure_agent_concurrency_slots(max_concurrent_agents)
        self.approval_manager = approval_manager or ApprovalManager(self.repository)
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
            workflow_version=data.get("workflow_version", 1),
        )

    @staticmethod
    def _definition_from_data(data: dict[str, Any]) -> WorkflowDefinition:
        agents = []
        for item in data["agents"]:
            condition_data = item.get("condition")
            condition = (
                AgentCondition(
                    source_agent_id=condition_data["source_agent_id"],
                    field_path=condition_data["field_path"],
                    equals=condition_data["equals"],
                )
                if condition_data is not None else None
            )
            agents.append(Agent(
                id=item["id"],
                name=item["name"],
                instructions=item["instructions"],
                model=item.get("model"),
                tools=tuple(item.get("tools", ())),
                max_retries=item.get("max_retries", 0),
                timeout_seconds=item.get("timeout_seconds"),
                condition=condition,
                depends_on=tuple(item.get("depends_on", ())),
            ))
        return WorkflowDefinition(
            name=data["name"],
            agents=tuple(agents),
            mode=WorkflowMode(data.get("mode", WorkflowMode.SEQUENTIAL.value)),
            max_concurrency=data.get("max_concurrency", 10),
            timeout_seconds=data.get("timeout_seconds"),
        )

    async def recover_interrupted_executions(self) -> dict[str, list[dict[str, str]]]:
        """Automatically resume interrupted runs that pass the normal safety checks.

        A competing API process may claim a run first. The durable execution lease
        makes that race safe; runs that cannot be replayed remain interrupted.
        """
        self.repository.interrupt_incomplete_executions()
        self.repository.interrupt_pending_approvals()
        report: dict[str, list[dict[str, str]]] = {"resumed": [], "skipped": []}
        for item in self.repository.list_interrupted_executions():
            execution_id = item["execution_id"]
            try:
                resumed = await self.resume(execution_id, owner_id=item["owner_id"])
            except Exception as exc:
                report["skipped"].append({
                    "execution_id": execution_id,
                    "reason": str(exc),
                })
                continue
            if resumed:
                report["resumed"].append({"execution_id": execution_id})
            else:
                report["skipped"].append({
                    "execution_id": execution_id,
                    "reason": "Another worker claimed the execution or it is no longer resumable.",
                })
        return report

    async def resume(self, execution_id: str, *, owner_id: str | None = None) -> bool:
        """Resume an interrupted workflow only after strict recovery validation."""
        existing = self._executions.get(execution_id)
        if existing is not None:
            # A completed local task can leave an interrupted snapshot in memory
            # after lease loss or a failed recovery attempt. Allow that run to be
            # claimed again, but never replace a task that is still active.
            if (
                existing.snapshot.status != "interrupted"
                or (
                    existing.task_handle is not None
                    and not existing.task_handle.done()
                )
            ):
                return False
            self._executions.pop(execution_id, None)
        self.repository.interrupt_incomplete_executions()
        self.repository.interrupt_pending_approvals()
        persisted = self.repository.get_execution(execution_id)
        if persisted is None or persisted["owner_id"] != owner_id:
            return False
        if persisted["status"] != "interrupted":
            return False

        definition_data = persisted["definition"]
        definition = self._definition_from_data(definition_data)
        checkpoints = self.repository.get_agent_checkpoints(execution_id)
        checkpoint_results = tuple(
            AgentResult(item["agent_id"], item["output"], item["usage"])
            for item in checkpoints
        )
        checkpointed_agents = {item.agent_id for item in checkpoint_results}
        resume_tool_agents: set[str] = set()
        for agent in definition.agents:
            if not agent.tools or agent.id in checkpointed_agents:
                continue
            validator = getattr(self.runner, "validate_tool_resume", None)
            if not callable(validator):
                raise ValueError(
                    "This runner does not support strict tool transcript recovery."
                )
            try:
                if validator(execution_id, agent, self.repository):
                    resume_tool_agents.add(agent.id)
            except ToolTranscriptRecoveryError as exc:
                raise ValueError(
                    f"Tool-calling agent {agent.id!r} cannot be resumed safely: {exc}"
                ) from exc
        known_agent_ids = {agent.id for agent in definition.agents}
        if any(item.agent_id not in known_agent_ids for item in checkpoint_results):
            raise ValueError("Stored checkpoints do not match the saved workflow definition.")

        snapshot = ExecutionSnapshot(
            execution_id=execution_id,
            workflow_name=persisted["workflow_name"],
            workflow_version=persisted["workflow_version"],
            status="queued",
            task=persisted["task"],
            started_at=persisted["started_at"],
            finished_at=None,
            results=checkpoint_results,
        )
        if not self.repository.acquire_execution_lease(
            execution_id, self.worker_id, self.lease_ttl_seconds
        ):
            return False
        record = _Execution(
            snapshot=snapshot,
            definition_data=definition_data,
            owner_id=persisted["owner_id"],
            resume_tool_agents=frozenset(resume_tool_agents),
            lease_worker_id=self.worker_id,
        )
        try:
            self.repository.save_execution(
                snapshot, definition_data, persisted["owner_id"], lease_worker_id=self.worker_id
            )
            self._executions[execution_id] = record
            record.task_handle = asyncio.create_task(
                self._run(record, definition, persisted["task"]),
                name=f"workflow-resume-{execution_id}",
            )
        except Exception:
            self.repository.release_execution_lease(execution_id, self.worker_id)
            self._executions.pop(execution_id, None)
            raise
        return True

    async def start(self, definition: WorkflowDefinition, task: str, *, owner_id: str | None = None) -> str:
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
        definition_data = self._definition_data(definition)
        version = self.repository.save_definition(definition.name, definition_data, now, owner_id)
        snapshot = ExecutionSnapshot(
            execution_id=snapshot.execution_id, workflow_name=snapshot.workflow_name,
            status=snapshot.status, task=snapshot.task, started_at=snapshot.started_at,
            finished_at=snapshot.finished_at, workflow_version=version,
        )
        if not self.repository.acquire_execution_lease(
            execution_id, self.worker_id, self.lease_ttl_seconds
        ):
            raise RuntimeError("Could not acquire the new workflow execution lease.")
        record = _Execution(
            snapshot=snapshot,
            definition_data=definition_data,
            owner_id=owner_id,
            lease_worker_id=self.worker_id,
        )
        try:
            self.repository.save_execution(
                snapshot, definition_data, owner_id, lease_worker_id=self.worker_id
            )
            self._executions[execution_id] = record
            record.task_handle = asyncio.create_task(
                self._run(record, definition, task),
                name=f"workflow-{execution_id}",
            )
        except Exception:
            self.repository.release_execution_lease(execution_id, self.worker_id)
            self._executions.pop(execution_id, None)
            raise
        return execution_id

    async def _publish(self, record: _Execution, event: RuntimeEvent) -> None:
        record.events.append(event)
        self.repository.save_event(
            record.snapshot.execution_id, event, lease_worker_id=record.lease_worker_id
        )
        for queue in tuple(record.subscribers):
            await queue.put(event)

    async def _heartbeat_execution_lease(self, record: _Execution) -> None:
        if record.lease_worker_id is None:
            return
        while True:
            await asyncio.sleep(self.lease_heartbeat_interval_seconds)
            try:
                renewed = self.repository.renew_execution_lease(
                    record.snapshot.execution_id,
                    record.lease_worker_id,
                    self.lease_ttl_seconds,
                )
            except Exception:
                renewed = False
            if renewed:
                try:
                    self.repository.renew_agent_slots(
                        record.snapshot.execution_id,
                        record.lease_worker_id,
                        self.lease_ttl_seconds,
                    )
                except Exception:
                    # If slot renewal fails, the slots expire and another worker may
                    # reclaim them; stop this worker rather than exceed the shared cap.
                    record.lease_lost = True
                    if record.task_handle is not None and not record.task_handle.done():
                        record.task_handle.cancel()
                    return
                if self.repository.is_execution_cancel_requested(record.snapshot.execution_id):
                    record.cancel_requested = True
                    if record.task_handle is not None and not record.task_handle.done():
                        record.task_handle.cancel()
                    return
                continue
            persisted = self.repository.get_execution(record.snapshot.execution_id)
            lease = self.repository.get_execution_lease(record.snapshot.execution_id)
            if (
                persisted is not None
                and persisted["status"] in {"completed", "failed", "cancelled", "timed_out"}
                and lease is not None
                and lease["worker_id"] == record.lease_worker_id
            ):
                return
            record.lease_lost = True
            if record.task_handle is not None and not record.task_handle.done():
                record.task_handle.cancel()
            return

    async def _run(
        self,
        record: _Execution,
        definition: WorkflowDefinition,
        task: str,
    ) -> None:
        if (
            record.lease_worker_id is None
            or not self.repository.renew_execution_lease(
                record.snapshot.execution_id,
                record.lease_worker_id,
                self.lease_ttl_seconds,
            )
        ):
            record.lease_lost = True
            record.snapshot = ExecutionSnapshot(
                execution_id=record.snapshot.execution_id,
                workflow_name=record.snapshot.workflow_name,
                workflow_version=record.snapshot.workflow_version,
                status="interrupted",
                task=task,
                started_at=record.snapshot.started_at,
                finished_at=None,
                results=record.snapshot.results,
                error="Worker lease was lost before execution could start.",
            )
            if record.lease_worker_id is not None:
                self.repository.release_execution_lease(
                    record.snapshot.execution_id, record.lease_worker_id
                )
            for queue in tuple(record.subscribers):
                await queue.put(None)
            return
        if self.repository.is_execution_cancel_requested(record.snapshot.execution_id):
            record.cancel_requested = True
            record.snapshot = ExecutionSnapshot(
                execution_id=record.snapshot.execution_id,
                workflow_name=record.snapshot.workflow_name,
                workflow_version=record.snapshot.workflow_version,
                status="cancelled",
                task=task,
                started_at=record.snapshot.started_at,
                finished_at=datetime.now(timezone.utc),
                results=record.snapshot.results,
                error="Execution cancelled by request.",
            )
            self.repository.save_execution(
                record.snapshot, record.definition_data, record.owner_id,
                lease_worker_id=record.lease_worker_id,
            )
            if record.lease_worker_id is not None:
                self.repository.release_execution_lease(
                    record.snapshot.execution_id, record.lease_worker_id
                )
            for queue in tuple(record.subscribers):
                await queue.put(None)
            return
        heartbeat_task = asyncio.create_task(
            self._heartbeat_execution_lease(record),
            name=f"workflow-lease-heartbeat-{record.snapshot.execution_id}",
        )
        current = record.snapshot
        record.snapshot = ExecutionSnapshot(
            execution_id=current.execution_id,
            workflow_name=current.workflow_name,
            workflow_version=current.workflow_version,
            status="running",
            task=current.task,
            started_at=current.started_at,
            finished_at=None,
        )
        try:
            self.repository.save_execution(
                record.snapshot, record.definition_data, record.owner_id,
                lease_worker_id=record.lease_worker_id,
            )
        except Exception as exc:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            if record.lease_worker_id is not None:
                self.repository.release_execution_lease(
                    current.execution_id, record.lease_worker_id
                )
            if not isinstance(exc, ValueError) or "worker lease" not in str(exc).lower():
                raise
            record.lease_lost = True
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                workflow_version=current.workflow_version,
                status="interrupted",
                task=task,
                started_at=current.started_at,
                finished_at=None,
                results=current.results,
                error=str(exc),
            )
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            if record.lease_worker_id is not None:
                self.repository.release_execution_lease(
                    current.execution_id, record.lease_worker_id
                )
            for queue in tuple(record.subscribers):
                await queue.put(None)
            return

        async def on_event(event: RuntimeEvent) -> None:
            await self._publish(record, event)

        executor_type = (
            ParallelExecutor
            if definition.mode == WorkflowMode.PARALLEL
            else GraphExecutor
            if definition.mode == WorkflowMode.GRAPH
            else SequentialExecutor
        )
        async def on_approval_created(request: ApprovalRequest) -> None:
            active = record.snapshot
            record.snapshot = ExecutionSnapshot(
                execution_id=active.execution_id,
                workflow_name=active.workflow_name,
                workflow_version=active.workflow_version,
                status="waiting_for_approval",
                task=active.task,
                started_at=active.started_at,
                finished_at=None,
                results=active.results,
                error=active.error,
            )
            self.repository.save_execution(
                record.snapshot, record.definition_data, record.owner_id,
                lease_worker_id=record.lease_worker_id,
            )
            await self._publish(
                record,
                RuntimeEvent(
                    name="tool.approval.requested",
                    workflow_id=request.execution_id,
                    agent_id=request.agent_id,
                    data={"approval_id": request.approval_id, "tool_name": request.tool_name},
                ),
            )

        async def approval_handler(agent_id: str, tool_name: str, arguments: dict[str, Any], call_index: int | None = None) -> bool | str:
            approved = await self.approval_manager.request(
                current.execution_id,
                agent_id,
                tool_name,
                arguments,
                call_index=call_index,
                on_created=on_approval_created,
            )
            fingerprint = arguments_fingerprint(arguments)
            resolved_matches = [
                item for item in self.approval_manager.list_for_execution(current.execution_id)
                if item.agent_id == agent_id
                and item.tool_name == tool_name
                and item.call_index == call_index
                and item.arguments_fingerprint == fingerprint
                and item.status in {"approved", "rejected"}
            ]
            if len(resolved_matches) == 1 and record.snapshot.status == "waiting_for_approval":
                active = record.snapshot
                if not self.approval_manager.has_pending(current.execution_id):
                    record.snapshot = ExecutionSnapshot(
                        execution_id=active.execution_id,
                        workflow_name=active.workflow_name,
                        workflow_version=active.workflow_version,
                        status="running",
                        task=active.task,
                        started_at=active.started_at,
                        finished_at=None,
                        results=active.results,
                    )
                    self.repository.save_execution(
                        record.snapshot, record.definition_data, record.owner_id,
                        lease_worker_id=record.lease_worker_id,
                    )
                await self._publish(
                    record,
                    RuntimeEvent(
                        name="tool.approval.resolved",
                        workflow_id=current.execution_id,
                        agent_id=agent_id,
                        data={
                            "approval_id": resolved_matches[0].approval_id,
                            "tool_name": tool_name,
                            "decision": resolved_matches[0].status,
                            "decided_by": resolved_matches[0].decided_by,
                        },
                    ),
                )
            if not approved or call_index is None:
                return approved
            matching = [
                item for item in self.approval_manager.list_for_execution(current.execution_id)
                if item.agent_id == agent_id and item.tool_name == tool_name
                and item.call_index == call_index
                and item.arguments_fingerprint == fingerprint
                and item.status == "approved"
            ]
            if len(matching) != 1:
                raise RuntimeError("Approved tool call does not resolve to one exact approval record.")
            return matching[0].approval_id

        limited_runner = _ConcurrencyLimitedRunner(
            self.runner,
            definition.max_concurrency,
            self._global_semaphore,
            approval_handler,
            lambda result: self.repository.save_agent_checkpoint(
                current.execution_id, result, lease_worker_id=record.lease_worker_id
            ),
            self.repository,
            current.execution_id,
            record.resume_tool_agents,
            record.lease_worker_id,
            self.lease_ttl_seconds,
        )
        try:
            execution = executor_type(limited_runner, on_event).run(
                task, definition.agents, completed_results=current.results
            )
            results = (
                await asyncio.wait_for(execution, timeout=definition.timeout_seconds)
                if definition.timeout_seconds is not None
                else await execution
            )
            if self.repository.is_execution_cancel_requested(current.execution_id):
                record.cancel_requested = True
                record.snapshot = ExecutionSnapshot(
                    execution_id=current.execution_id,
                    workflow_name=current.workflow_name,
                    workflow_version=current.workflow_version,
                    status="cancelled",
                    task=task,
                    started_at=current.started_at,
                    finished_at=datetime.now(timezone.utc),
                    results=tuple(results),
                    error="Execution cancelled by request.",
                )
                self.repository.save_execution(
                    record.snapshot, self._definition_data(definition), record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
                return
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                workflow_version=current.workflow_version,
                status="completed",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
                results=tuple(results),
            )
            self.repository.save_execution(
                    record.snapshot, self._definition_data(definition), record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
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
                workflow_version=current.workflow_version,
                status="timed_out",
                task=task,
                started_at=current.started_at,
                finished_at=datetime.now(timezone.utc),
                error=timeout_message,
            )
            self.repository.save_execution(
                    record.snapshot, self._definition_data(definition), record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
        except asyncio.CancelledError:
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                workflow_version=current.workflow_version,
                status="interrupted" if record.lease_lost else "cancelled",
                task=task,
                started_at=current.started_at,
                finished_at=None if record.lease_lost else datetime.now(timezone.utc),
                results=current.results,
                error=(
                    "Worker execution lease was lost; execution stopped to prevent concurrent work."
                    if record.lease_lost else "Execution cancelled by request." if record.cancel_requested else None
                ),
            )
            if not record.lease_lost:
                self.repository.save_execution(
                    record.snapshot, self._definition_data(definition), record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
            raise
        except ToolTranscriptRecoveryError as exc:
            lease_lost = "worker lease" in str(exc).lower()
            record.lease_lost = record.lease_lost or lease_lost
            record.snapshot = ExecutionSnapshot(
                execution_id=current.execution_id,
                workflow_name=current.workflow_name,
                workflow_version=current.workflow_version,
                status="interrupted",
                task=task,
                started_at=current.started_at,
                finished_at=None,
                results=current.results,
                error=str(exc),
            )
            if not lease_lost:
                self.repository.save_execution(
                    record.snapshot, self._definition_data(definition), record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
        except Exception as exc:
            recovery_error = (
                exc
                if isinstance(exc, (ToolTranscriptRecoveryError, ToolInvocationRecoveryError, ValueError))
                else exc.__cause__
            )
            lease_error = (
                recovery_error
                if isinstance(recovery_error, (ToolTranscriptRecoveryError, ToolInvocationRecoveryError, ValueError))
                and "worker lease" in str(recovery_error).lower()
                else None
            )
            if isinstance(recovery_error, ToolTranscriptRecoveryError) or lease_error is not None:
                record.lease_lost = record.lease_lost or lease_error is not None
                record.snapshot = ExecutionSnapshot(
                    execution_id=current.execution_id,
                    workflow_name=current.workflow_name,
                    workflow_version=current.workflow_version,
                    status="interrupted",
                    task=task,
                    started_at=current.started_at,
                    finished_at=None,
                    results=current.results,
                    error=str(recovery_error),
                )
                if lease_error is None:
                    self.repository.save_execution(
                    record.snapshot, self._definition_data(definition), record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
            else:
                record.snapshot = ExecutionSnapshot(
                    execution_id=current.execution_id,
                    workflow_name=current.workflow_name,
                    workflow_version=current.workflow_version,
                    status="failed",
                    task=task,
                    started_at=current.started_at,
                    finished_at=datetime.now(timezone.utc),
                    error=str(exc),
                )
                self.repository.save_execution(
                    record.snapshot, self._definition_data(definition), record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
        finally:
            heartbeat_task.cancel()
            await asyncio.gather(heartbeat_task, return_exceptions=True)
            if record.lease_worker_id is not None:
                self.repository.release_execution_lease(
                    current.execution_id, record.lease_worker_id
                )
            for queue in tuple(record.subscribers):
                await queue.put(None)

    def get(self, execution_id: str) -> ExecutionSnapshot | None:
        record = self._executions.get(execution_id)
        if record:
            return record.snapshot
        persisted = self.repository.get_execution(execution_id)
        return self._snapshot_from_data(persisted) if persisted else None

    def definition_for_execution(self, execution_id: str) -> dict[str, Any] | None:
        persisted = self.repository.get_execution(execution_id)
        return persisted.get("definition") if persisted is not None else None

    def save_definition(
        self,
        definition: WorkflowDefinition,
        *,
        owner_id: str | None = None,
        canvas: dict[str, Any] | None = None,
    ) -> int:
        """Validate and persist a reusable workflow definition as a new version."""
        data = self._definition_data(definition)
        if canvas is not None:
            data["canvas"] = canvas
        return self.repository.save_definition(
            definition.name,
            data,
            datetime.now(timezone.utc),
            owner_id,
        )

    def list_definitions(self, *, owner_id: str | None = None) -> list[dict[str, Any]]:
        return self.repository.list_definitions(owner_id=owner_id)

    def get_latest_definition(
        self, name: str, *, owner_id: str | None = None
    ) -> dict[str, Any] | None:
        return self.repository.get_latest_definition(name, owner_id=owner_id)

    def list_definition_versions(self, name: str, *, owner_id: str | None = None) -> list[dict[str, Any]]:
        return self.repository.list_definition_versions(name, owner_id=owner_id)

    def get_definition_version(self, name: str, version: int, *, owner_id: str | None = None) -> dict[str, Any] | None:
        return self.repository.get_definition_version(name, version, owner_id=owner_id)

    def events(self, execution_id: str, after: int = 0) -> tuple[RuntimeEvent, ...] | None:
        return self.repository.get_events(execution_id, after)

    async def stream(self, execution_id: str):
        after = 0
        terminal_statuses = {"completed", "failed", "cancelled", "timed_out", "interrupted"}
        while True:
            batch = self.repository.get_events(execution_id, after)
            if batch is None:
                return
            if batch:
                for event in batch:
                    yield event
                after += len(batch)
                continue
            snapshot = self.get(execution_id)
            if snapshot is None or snapshot.status in terminal_statuses:
                return
            await asyncio.sleep(self.event_poll_interval_seconds)

    def get_approval(self, approval_id: str) -> ApprovalRequest | None:
        return self.approval_manager.get(approval_id)

    def approvals(self, execution_id: str) -> tuple[ApprovalRequest, ...] | None:
        if self.get(execution_id) is None:
            return None
        return self.approval_manager.list_for_execution(execution_id)

    async def decide_approval(
        self, approval_id: str, approved: bool, *, decided_by: str | None = None
    ) -> ApprovalRequest | None:
        pending = self.approval_manager.get(approval_id)
        if pending is None:
            return None
        snapshot = self.get(pending.execution_id)
        lease = self.repository.get_execution_lease(pending.execution_id)
        if (
            snapshot is None
            or snapshot.status not in {"queued", "running", "waiting_for_approval"}
            or lease is None
            or lease["expires_at"] <= datetime.now(timezone.utc)
        ):
            return None
        record = self._executions.get(pending.execution_id)
        if record is not None and lease["worker_id"] != record.lease_worker_id:
            return None
        request = self.approval_manager.decide(
            approval_id, approved, decided_by=decided_by
        )
        if request is None:
            return None
        if record is not None:
            await self._publish(
                record,
                RuntimeEvent(
                    name="tool.approval.resolved",
                    workflow_id=request.execution_id,
                    agent_id=request.agent_id,
                    data={"approval_id": request.approval_id, "tool_name": request.tool_name, "decision": request.status, "decided_by": request.decided_by},
                ),
            )
            if not self.approval_manager.has_pending(request.execution_id) and record.snapshot.status == "waiting_for_approval":
                active = record.snapshot
                record.snapshot = ExecutionSnapshot(
                    execution_id=active.execution_id,
                    workflow_name=active.workflow_name,
                    workflow_version=active.workflow_version,
                    status="running",
                    task=active.task,
                    started_at=active.started_at,
                    finished_at=None,
                    results=active.results,
                    error=active.error,
                )
                self.repository.save_execution(
                record.snapshot, record.definition_data, record.owner_id,
                lease_worker_id=record.lease_worker_id,
            )
        return request

    def list_executions(self, limit: int = 50, *, owner_id: str | None = None) -> list[dict[str, Any]]:
        return self.repository.list_executions(limit, owner_id=owner_id)

    async def cancel(self, execution_id: str) -> bool:
        if not self.repository.request_execution_cancel(execution_id):
            return False
        record = self._executions.get(execution_id)
        if record is None or record.task_handle is None or record.task_handle.done():
            # The owning process observes the durable request in its heartbeat loop.
            return True
        if (
            record.lease_worker_id is None
            or not self.repository.renew_execution_lease(
                execution_id, record.lease_worker_id, self.lease_ttl_seconds
            )
        ):
            record.lease_lost = True
        record.cancel_requested = True
        record.task_handle.cancel()
        await asyncio.gather(record.task_handle, return_exceptions=True)
        if record.snapshot.status in {"queued", "running", "waiting_for_approval"}:
            active = record.snapshot
            record.snapshot = ExecutionSnapshot(
                execution_id=active.execution_id,
                workflow_name=active.workflow_name,
                workflow_version=active.workflow_version,
                status="interrupted" if record.lease_lost else "cancelled",
                task=active.task,
                started_at=active.started_at,
                finished_at=None if record.lease_lost else datetime.now(timezone.utc),
                results=active.results,
                error=(
                    "Worker lease was lost during cancellation."
                    if record.lease_lost else "Execution cancelled by request."
                ),
            )
            if not record.lease_lost:
                self.repository.save_execution(
                    record.snapshot, record.definition_data, record.owner_id,
                    lease_worker_id=record.lease_worker_id,
                )
            if record.lease_worker_id is not None:
                self.repository.release_execution_lease(
                    execution_id, record.lease_worker_id
                )
        return True
