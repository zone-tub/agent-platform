import hashlib
import inspect
import json
from datetime import datetime, timezone
from typing import Any

from engine.tools.permissions import ApprovalHandler, ToolPermissions
from engine.tools.registry import ToolRegistry
from engine.tools.types import Tool, ToolCall, ToolResult


class ToolPermissionError(PermissionError):
    pass


class ToolApprovalDenied(PermissionError):
    pass


class ToolInvocationRecoveryError(RuntimeError):
    """Raised when an invocation cannot safely be executed or replayed."""


def arguments_fingerprint(arguments: dict[str, Any]) -> str:
    """Return a stable SHA-256 fingerprint for JSON-compatible tool arguments."""
    canonical = json.dumps(
        arguments,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def tool_contract_fingerprint(tool: Tool) -> str:
    """Fingerprint the declared tool contract; bump contract_version for behavior changes."""
    contract = {
        "name": tool.name,
        "description": tool.description,
        "contract_version": tool.contract_version,
        "parameters": tool.parameters,
        "requires_approval": tool.requires_approval,
        "supports_idempotency": tool.supports_idempotency,
        "idempotency_key_parameter": tool.idempotency_key_parameter,
        "idempotency_retention_seconds": tool.idempotency_retention_seconds,
    }
    canonical = json.dumps(
        contract,
        sort_keys=True,
        separators=(",", ":"),
        ensure_ascii=False,
        allow_nan=False,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def invocation_idempotency_key(execution_id: str, agent_id: str, call_index: int) -> str:
    identity = f"{execution_id}\0{agent_id}\0{call_index}"
    return "toolinv:" + hashlib.sha256(identity.encode("utf-8")).hexdigest()


class ToolExecutor:
    def __init__(
        self,
        registry: ToolRegistry,
        permissions: ToolPermissions,
        approval_handler: ApprovalHandler | None = None,
    ):
        self.registry = registry
        self.permissions = permissions
        self.approval_handler = approval_handler

    async def execute(
        self,
        *,
        agent_id: str,
        call: ToolCall,
        approval_handler: ApprovalHandler | None = None,
        invocation_repository=None,
        execution_id: str | None = None,
        call_index: int | None = None,
        lease_worker_id: str | None = None,
    ) -> ToolResult:
        if not self.permissions.allows(call.tool_name):
            raise ToolPermissionError(
                f"Agent {agent_id!r} is not allowed to use {call.tool_name!r}."
            )

        tool = self.registry.get(call.tool_name)
        contract_fingerprint = tool_contract_fingerprint(tool)
        existing_invocation = None
        approval_id = None
        if invocation_repository is not None:
            if not execution_id or call_index is None:
                raise ValueError(
                    "execution_id and call_index are required when invocation persistence is enabled."
                )
            existing_invocation = invocation_repository.get_tool_invocation_at_position(
                execution_id, agent_id, call_index
            )
            if existing_invocation is not None:
                expected_fingerprint = arguments_fingerprint(call.arguments)
                if (
                    existing_invocation["tool_name"] != call.tool_name
                    or existing_invocation["arguments_fingerprint"] != expected_fingerprint
                ):
                    raise ToolInvocationRecoveryError(
                        "Saved tool invocation does not match the replayed tool name and arguments."
                    )
                saved_contract = existing_invocation.get("tool_contract_fingerprint")
                if saved_contract is None and existing_invocation["status"] != "succeeded":
                    raise ToolInvocationRecoveryError(
                        "Legacy tool invocation has no contract fingerprint and cannot be replayed safely."
                    )
                if saved_contract is not None and saved_contract != contract_fingerprint:
                    raise ToolInvocationRecoveryError(
                        "Registered tool contract differs from the contract used for the saved invocation."
                    )
                approval_id = existing_invocation.get("approval_id")
                if tool.requires_approval:
                    approval = (
                        invocation_repository.get_approval(approval_id)
                        if approval_id else None
                    )
                    if approval is None or (
                        approval["status"] != "approved"
                        or approval["execution_id"] != execution_id
                        or approval["agent_id"] != agent_id
                        or approval["call_index"] != call_index
                        or approval["tool_name"] != call.tool_name
                        or approval["arguments_fingerprint"] != expected_fingerprint
                    ):
                        raise ToolApprovalDenied(
                            "Saved tool invocation has no matching approved authorization."
                        )
                if existing_invocation["status"] == "succeeded":
                    return ToolResult(
                        tool_name=call.tool_name,
                        output=existing_invocation["output"],
                    )
                if existing_invocation["status"] in ("running", "failed") and not tool.supports_idempotency:
                    detail = (
                        "previously failed" if existing_invocation["status"] == "failed"
                        else "is still running"
                    )
                    raise ToolInvocationRecoveryError(
                        f"Tool invocation {existing_invocation['invocation_id']} {detail}; "
                        "its external outcome is unknown and the registered tool has no "
                        "idempotency contract, so it will not be replayed."
                    )

        if tool.requires_approval and existing_invocation is None:
            handler = approval_handler or self.approval_handler
            if handler is None:
                raise ToolApprovalDenied(
                    f"Tool {call.tool_name!r} requires approval, but no approval handler is configured."
                )
            try:
                handler_parameters = inspect.signature(handler).parameters.values()
                accepts_call_index = any(
                    item.kind == inspect.Parameter.VAR_POSITIONAL
                    for item in handler_parameters
                ) or len(inspect.signature(handler).parameters) >= 4
            except (TypeError, ValueError):
                accepts_call_index = True
            if accepts_call_index:
                approval_result = await handler(
                    agent_id, call.tool_name, call.arguments, call_index
                )
            else:
                approval_result = await handler(
                    agent_id, call.tool_name, call.arguments
                )
            if not approval_result:
                raise ToolApprovalDenied(
                    f"Execution of {call.tool_name!r} was not approved."
                )
            approval_id = (
                approval_result if isinstance(approval_result, str) else None
            )

        if tool.supports_idempotency and tool.idempotency_key_parameter in call.arguments:
            raise ValueError(
                f"Tool arguments must not supply reserved idempotency parameter "
                f"{tool.idempotency_key_parameter!r}."
            )

        if tool.requires_approval and invocation_repository is not None and approval_id is None:
            raise ToolApprovalDenied(
                "Durable invocation persistence requires an approval handler to return "
                "the exact approved approval ID."
            )
        invocation = None
        if tool.supports_idempotency and invocation_repository is None:
            raise ValueError(
                f"Idempotent tool {call.tool_name!r} requires durable invocation persistence."
            )
        if invocation_repository is not None:
            fingerprint = arguments_fingerprint(call.arguments)
            invocation = invocation_repository.prepare_tool_invocation(
                execution_id,
                agent_id,
                call_index,
                call.tool_name,
                fingerprint,
                tool_contract_fingerprint=contract_fingerprint,
                idempotency_key=invocation_idempotency_key(
                    execution_id, agent_id, call_index
                ),
                approval_id=approval_id,
            )
            if invocation["status"] == "succeeded":
                return ToolResult(
                    tool_name=call.tool_name,
                    output=invocation["output"],
                )
            if invocation["status"] in ("running", "failed"):
                if not tool.supports_idempotency:
                    raise ToolInvocationRecoveryError(
                        f"Tool invocation {invocation['invocation_id']} has an uncertain outcome "
                        "and the registered tool has no idempotency contract, so it will not be replayed."
                    )
                age_seconds = (
                    datetime.now(timezone.utc) - invocation["created_at"]
                ).total_seconds()
                if age_seconds >= tool.idempotency_retention_seconds:
                    raise ToolInvocationRecoveryError(
                        f"Tool invocation {invocation['invocation_id']} is older than the "
                        "registered idempotency retention window and cannot be retried safely."
                    )
                try:
                    invocation = invocation_repository.retry_tool_invocation(
                        invocation["invocation_id"],
                        lease_worker_id=lease_worker_id,
                    )
                except ValueError as exc:
                    if "worker lease" in str(exc).lower():
                        raise ToolInvocationRecoveryError(str(exc)) from exc
                    raise
            elif invocation["status"] == "prepared":
                try:
                    invocation = invocation_repository.mark_tool_invocation_running(
                        invocation["invocation_id"],
                        lease_worker_id=lease_worker_id,
                    )
                except ValueError as exc:
                    if "worker lease" in str(exc).lower():
                        raise ToolInvocationRecoveryError(str(exc)) from exc
                    raise

        handler_arguments = dict(call.arguments)
        if tool.supports_idempotency:
            handler_arguments[tool.idempotency_key_parameter] = invocation["idempotency_key"]

        try:
            output = tool.handler(**handler_arguments)
            if inspect.isawaitable(output):
                output = await output
        except BaseException as exc:
            if invocation is not None and not isinstance(exc, (KeyboardInterrupt, SystemExit)):
                invocation_repository.fail_tool_invocation(
                    invocation["invocation_id"],
                    f"{type(exc).__name__}: {exc}",
                )
            raise

        if invocation is not None:
            # If persisting the result fails, leave the invocation running. The
            # side effect may already have happened and must not be repeated.
            invocation_repository.complete_tool_invocation(
                invocation["invocation_id"],
                output,
            )

        return ToolResult(tool_name=call.tool_name, output=output)
