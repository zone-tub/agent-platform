from dataclasses import dataclass, field
from typing import Any, Protocol

from engine.execution.errors import WorkflowValidationError


@dataclass(frozen=True, slots=True)
class Agent:
    id: str
    name: str
    instructions: str
    model: str | None = None
    tools: tuple[str, ...] = ()
    max_retries: int = 0
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        if isinstance(self.max_retries, bool) or not isinstance(self.max_retries, int) or self.max_retries < 0:
            raise WorkflowValidationError("Agent max_retries must be a non-negative integer.")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise WorkflowValidationError("Agent timeout_seconds must be greater than zero.")


@dataclass(slots=True)
class AgentContext:
    task: str
    state: dict[str, Any] = field(default_factory=dict)


@dataclass(frozen=True, slots=True)
class AgentResult:
    agent_id: str
    output: Any


class AgentRunner(Protocol):
    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        ...
