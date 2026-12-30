from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class ProviderToolCall:
    id: str
    name: str
    arguments: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class ProviderUsage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    total_tokens: int | None = None


@dataclass(frozen=True, slots=True)
class ProviderResponse:
    content: str | None = None
    tool_calls: tuple[ProviderToolCall, ...] = ()
    usage: ProviderUsage | None = None


class ModelProvider(Protocol):
    async def generate(
        self,
        *,
        model: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        **options: Any,
    ) -> str:
        ...
