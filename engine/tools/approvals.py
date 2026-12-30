import asyncio
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any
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


@dataclass(slots=True)
class _PendingApproval:
    request: ApprovalRequest
    decision: asyncio.Future[bool]


class ApprovalManager:
    """Coordinate explicit human decisions for sensitive tool calls."""

    def __init__(self):
        self._requests: dict[str, _PendingApproval] = {}
        self._by_execution: dict[str, list[str]] = {}

    async def request(
        self, execution_id: str, agent_id: str, tool_name: str, arguments: dict[str, Any]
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
        )
        self._requests[approval_id] = _PendingApproval(request, future)
        self._by_execution.setdefault(execution_id, []).append(approval_id)
        try:
            return await future
        except asyncio.CancelledError:
            self._requests.pop(approval_id, None)
            raise

    def list_for_execution(self, execution_id: str) -> tuple[ApprovalRequest, ...]:
        return tuple(
            self._requests[item].request
            for item in self._by_execution.get(execution_id, ())
            if item in self._requests
        )

    def decide(self, approval_id: str, approved: bool) -> ApprovalRequest | None:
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
        )
        pending.request = updated
        if not pending.decision.done():
            pending.decision.set_result(approved)
        return updated
