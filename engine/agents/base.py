"""Framework-independent contracts for agents."""
from dataclasses import dataclass, field
from typing import Any, Protocol


@dataclass(frozen=True)
class Agent:
    """A named worker in a workflow."""

    id: str
    name: str
    instructions: str


@dataclass
class AgentContext:
    """Information and shared state available during an agent run."""

    task: str
    state: dict[str, Any] = field(default_factory=dict)


@dataclass
class AgentResult:
    """Structured output returned by an agent."""

    agent_id: str
    output: Any


class AgentRunner(Protocol):
    """Adapter implemented by model-backed or deterministic agent runners."""

    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        """Execute one agent and return its structured result."""
        ...
