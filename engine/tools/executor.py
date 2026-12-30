import inspect
from typing import Any

from engine.tools.permissions import ApprovalHandler, ToolPermissions
from engine.tools.registry import ToolRegistry
from engine.tools.types import ToolCall, ToolResult


class ToolPermissionError(PermissionError):
    pass


class ToolApprovalDenied(PermissionError):
    pass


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
    ) -> ToolResult:
        if not self.permissions.allows(call.tool_name):
            raise ToolPermissionError(
                f"Agent {agent_id!r} is not allowed to use {call.tool_name!r}."
            )

        tool = self.registry.get(call.tool_name)
        if tool.requires_approval:
            handler = approval_handler or self.approval_handler
            if handler is None:
                raise ToolApprovalDenied(
                    f"Tool {call.tool_name!r} requires approval, but no approval handler is configured."
                )
            approved = await handler(
                agent_id,
                call.tool_name,
                call.arguments,
            )
            if not approved:
                raise ToolApprovalDenied(
                    f"Execution of {call.tool_name!r} was not approved."
                )

        output = tool.handler(**call.arguments)
        if inspect.isawaitable(output):
            output = await output

        return ToolResult(tool_name=call.tool_name, output=output)
