from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class AgentCondition:
    source_agent_id: str
    field_path: str
    equals: Any

    def __post_init__(self) -> None:
        if not self.source_agent_id.strip():
            raise ValueError("Condition source_agent_id must not be empty.")
        if not self.field_path.strip():
            raise ValueError("Condition field_path must not be empty.")


@dataclass(frozen=True, slots=True)
class Agent:
    id: str
    name: str
    instructions: str
    model: str | None = None
    tools: tuple[str, ...] = ()
    max_retries: int = 0
    timeout_seconds: float | None = None
    condition: AgentCondition | None = None
    depends_on: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise ValueError("Agent max_retries must be a non-negative integer.")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise ValueError("Agent timeout_seconds must be greater than zero.")


@dataclass(slots=True)
class AgentContext:
    task: str
    state: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AgentResult:
    agent_id: str
    output: Any
    usage: dict[str, int] | None = None


class AgentRunner(Protocol):
    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        ...
