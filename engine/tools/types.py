from dataclasses import dataclass, field
from typing import Any, Awaitable, Callable


ToolCallable = Callable[..., Any | Awaitable[Any]]


@dataclass(frozen=True, slots=True)
class Tool:
    name: str
    description: str
    handler: ToolCallable
    requires_approval: bool = False
    parameters: dict[str, Any] = field(default_factory=lambda: {
        "type": "object",
        "properties": {},
    })
    supports_idempotency: bool = False
    idempotency_key_parameter: str | None = None
    idempotency_retention_seconds: int | None = None
    contract_version: str = "1"


@dataclass(frozen=True, slots=True)
class ToolCall:
    tool_name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ToolResult:
    tool_name: str
    output: Any
