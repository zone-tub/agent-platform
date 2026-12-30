import asyncio
import hashlib
import json
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable
from uuid import uuid4


@dataclass(frozen=True, slots=True)
class ApprovalRequest:
    approval_id: str
    execution_id: str
    agent_id: str
    tool_name: str
    arguments: dict[str, Any]
    status: str
    created_at: datetime
    resolved_at: datetime | None = None
    decided_by: str | None = None
    call_index: int | None = None
    arguments_fingerprint: str | None = None


@dataclass(slots=True)
class _PendingApproval:
    request: ApprovalRequest
    decision: asyncio.Future[bool]


class ApprovalManager:
    """Coordinate explicit human decisions for sensitive tool calls."""

    def __init__(self, repository=None, *, poll_interval_seconds: float = 0.2):
        if poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be positive.")
        self.repository = repository
        self.poll_interval_seconds = poll_interval_seconds
        self._requests: dict[str, _PendingApproval] = {}
        self._by_execution: dict[str, list[str]] = {}
        if self.repository is not None:
            self.repository.interrupt_pending_approvals()

    async def request(
        self,
        execution_id: str,
        agent_id: str,
        tool_name: str,
        arguments: dict[str, Any],
        *,
        call_index: int | None = None,
        on_created: Callable[[ApprovalRequest], Awaitable[None]] | None = None,
    ) -> bool:
        approval_id = str(uuid4())
        future: asyncio.Future[bool] = asyncio.get_running_loop().create_future()
        request = ApprovalRequest(
            approval_id=approval_id,
            execution_id=execution_id,
            agent_id=agent_id,
            tool_name=tool_name,
            arguments=dict(arguments),
            status="pending",
            created_at=datetime.now(timezone.utc),
            call_index=call_index,
            arguments_fingerprint=hashlib.sha256(json.dumps(arguments, sort_keys=True, separators=(",", ":"), ensure_ascii=False, allow_nan=False).encode("utf-8")).hexdigest(),
        )
        self._requests[approval_id] = _PendingApproval(request, future)
        self._by_execution.setdefault(execution_id, []).append(approval_id)
        if self.repository is not None:
            self.repository.save_approval(request)
        try:
            if on_created is not None:
                await on_created(request)
            while True:
                try:
                    return await asyncio.wait_for(
                        asyncio.shield(future),
                        timeout=self.poll_interval_seconds,
                    )
                except asyncio.TimeoutError:
                    if self.repository is None:
                        continue
                    latest = self.get(approval_id)
                    if latest is not None and latest.status != "pending":
                        pending = self._requests.get(approval_id)
                        if pending is not None:
                            pending.request = latest
                        if not future.done():
                            future.set_result(latest.status == "approved")
        except asyncio.CancelledError:
            if self.repository is not None:
                self.repository.resolve_approval(
                    approval_id, False, status="cancelled"
                )
            else:
                pending = self._requests.get(approval_id)
                if pending is not None and pending.request.status == "pending":
                    pending.request = ApprovalRequest(
                        approval_id=request.approval_id,
                        execution_id=request.execution_id,
                        agent_id=request.agent_id,
                        tool_name=request.tool_name,
                        arguments=request.arguments,
                        status="cancelled",
                        created_at=request.created_at,
                        resolved_at=datetime.now(timezone.utc),
                        call_index=request.call_index,
                        arguments_fingerprint=request.arguments_fingerprint,
                    )
            raise
        except Exception:
            self._requests.pop(approval_id, None)
            ids = self._by_execution.get(execution_id, [])
            if approval_id in ids:
                ids.remove(approval_id)
            raise

    @staticmethod
    def _from_record(record: dict[str, Any]) -> ApprovalRequest:
        return ApprovalRequest(
            approval_id=record["approval_id"],
            execution_id=record["execution_id"],
            agent_id=record["agent_id"],
            tool_name=record["tool_name"],
            arguments=record["arguments"],
            status=record["status"],
            created_at=record["created_at"],
            resolved_at=record["resolved_at"],
            decided_by=record.get("decided_by"),
            call_index=record.get("call_index"),
            arguments_fingerprint=record.get("arguments_fingerprint"),
        )

    def list_for_execution(self, execution_id: str) -> tuple[ApprovalRequest, ...]:
        if self.repository is not None:
            return tuple(
                self._from_record(record)
                for record in self.repository.get_approvals(execution_id)
            )
        return tuple(
            self._requests[item].request
            for item in self._by_execution.get(execution_id, ())
            if item in self._requests
        )

    def get(self, approval_id: str) -> ApprovalRequest | None:
        if self.repository is not None:
            record = self.repository.get_approval(approval_id)
            return self._from_record(record) if record is not None else None
        pending = self._requests.get(approval_id)
        return pending.request if pending is not None else None

    def has_pending(self, execution_id: str) -> bool:
        return any(
            request.status == "pending"
            for request in self.list_for_execution(execution_id)
        )

    def decide(
        self, approval_id: str, approved: bool, *, decided_by: str | None = None
    ) -> ApprovalRequest | None:
        if self.repository is not None:
            record = self.repository.resolve_approval(
                approval_id, approved, decided_by=decided_by
            )
            if record is None:
                return None
            updated = self._from_record(record)
            pending = self._requests.get(approval_id)
            if pending is not None:
                pending.request = updated
                if not pending.decision.done():
                    pending.decision.set_result(approved)
            return updated

        pending = self._requests.get(approval_id)
        if pending is None or pending.request.status != "pending":
            return None
        updated = ApprovalRequest(
            approval_id=pending.request.approval_id,
            execution_id=pending.request.execution_id,
            agent_id=pending.request.agent_id,
            tool_name=pending.request.tool_name,
            arguments=pending.request.arguments,
            status="approved" if approved else "rejected",
            created_at=pending.request.created_at,
            resolved_at=datetime.now(timezone.utc),
            decided_by=decided_by,
            call_index=pending.request.call_index,
            arguments_fingerprint=pending.request.arguments_fingerprint,
        )
        pending.request = updated
        if not pending.decision.done():
            pending.decision.set_result(approved)
        return updated
