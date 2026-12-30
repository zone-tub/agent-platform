from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True, slots=True)
class Agent:
    id: str
    name: str
    instructions: str
    model: str | None = None
    tools: tuple[str, ...] = ()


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
