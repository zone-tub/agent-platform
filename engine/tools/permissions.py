from collections.abc import Awaitable, Callable
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ToolPermissions:
    allowed_tools: frozenset[str]

    def allows(self, tool_name: str) -> bool:
        return tool_name in self.allowed_tools


ApprovalHandler = Callable[[str, str, dict, int | None], Awaitable[bool | str]]
