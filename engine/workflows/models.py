from dataclasses import dataclass
from enum import Enum

from engine.agents.base import Agent
from engine.execution.errors import WorkflowValidationError


class WorkflowMode(str, Enum):
    SEQUENTIAL = "sequential"
    PARALLEL = "parallel"


@dataclass(frozen=True, slots=True)
class WorkflowDefinition:
    name: str
    agents: tuple[Agent, ...]
    mode: WorkflowMode = WorkflowMode.SEQUENTIAL

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise WorkflowValidationError("Workflow name must not be empty.")
        if not self.agents:
            raise WorkflowValidationError("A workflow must contain at least one agent.")
        ids = [agent.id for agent in self.agents]
        if len(ids) != len(set(ids)):
            raise WorkflowValidationError("Agent IDs must be unique.")

        positions = {agent.id: index for index, agent in enumerate(self.agents)}
        for index, agent in enumerate(self.agents):
            if agent.condition is None:
                continue
            if self.mode == WorkflowMode.PARALLEL:
                raise WorkflowValidationError("Conditional agents require sequential workflow mode.")
            source_index = positions.get(agent.condition.source_agent_id)
            if source_index is None or source_index >= index:
                raise WorkflowValidationError(
                    f"Condition for agent {agent.id!r} must reference an earlier agent."
                )
