from dataclasses import dataclass
from enum import Enum

from engine.agents.base import Agent
from engine.execution.errors import WorkflowValidationError


class WorkflowMode(str, Enum):
    SEQUENTIAL = "sequential"
    PARALLEL = "parallel"
    GRAPH = "graph"


@dataclass(frozen=True, slots=True)
class WorkflowDefinition:
    name: str
    agents: tuple[Agent, ...]
    mode: WorkflowMode = WorkflowMode.SEQUENTIAL
    max_concurrency: int = 10
    timeout_seconds: float | None = None

    def __post_init__(self) -> None:
        try:
            object.__setattr__(self, "mode", WorkflowMode(self.mode))
        except ValueError as exc:
            raise WorkflowValidationError(f"Unsupported workflow mode: {self.mode!r}.") from exc
        if not self.name.strip():
            raise WorkflowValidationError("Workflow name must not be empty.")
        if not self.agents:
            raise WorkflowValidationError("A workflow must contain at least one agent.")
        if isinstance(self.max_concurrency, bool) or not isinstance(self.max_concurrency, int) or self.max_concurrency < 1:
            raise WorkflowValidationError("Workflow max_concurrency must be a positive integer.")
        if self.timeout_seconds is not None and self.timeout_seconds <= 0:
            raise WorkflowValidationError("Workflow timeout_seconds must be greater than zero.")
        ids = [agent.id for agent in self.agents]
        if len(ids) != len(set(ids)):
            raise WorkflowValidationError("Agent IDs must be unique.")

        positions = {agent.id: index for index, agent in enumerate(self.agents)}
        if self.mode == WorkflowMode.PARALLEL and any(agent.depends_on for agent in self.agents):
            raise WorkflowValidationError("Agent dependencies require sequential or graph workflow mode.")
        known_ids = set(ids)
        for agent in self.agents:
            if len(agent.depends_on) != len(set(agent.depends_on)):
                raise WorkflowValidationError(f"Agent {agent.id!r} has duplicate dependencies.")
            unknown = set(agent.depends_on) - known_ids
            if unknown:
                raise WorkflowValidationError(
                    f"Agent {agent.id!r} depends on unknown agents: {sorted(unknown)}."
                )
            if agent.id in agent.depends_on:
                raise WorkflowValidationError(f"Agent {agent.id!r} cannot depend on itself.")
            if self.mode != WorkflowMode.GRAPH and any(
                positions[dependency] >= positions[agent.id] for dependency in agent.depends_on
            ):
                raise WorkflowValidationError(
                    f"Dependencies for agent {agent.id!r} must appear earlier unless graph mode is used."
                )

        if self.mode == WorkflowMode.GRAPH:
            completed: set[str] = set()
            remaining = {agent.id: set(agent.depends_on) for agent in self.agents}
            while remaining:
                ready = {agent_id for agent_id, deps in remaining.items() if deps <= completed}
                if not ready:
                    raise WorkflowValidationError("Workflow dependencies contain a cycle.")
                completed.update(ready)
                for agent_id in ready:
                    del remaining[agent_id]
        for index, agent in enumerate(self.agents):
            if agent.condition is None:
                continue
            source_index = positions.get(agent.condition.source_agent_id)
            if self.mode == WorkflowMode.PARALLEL:
                raise WorkflowValidationError("Conditional agents require sequential or graph workflow mode.")
            if source_index is None:
                raise WorkflowValidationError(
                    f"Condition for agent {agent.id!r} references an unknown agent."
                )
            if self.mode == WorkflowMode.GRAPH:
                if agent.condition.source_agent_id not in agent.depends_on:
                    raise WorkflowValidationError(
                        f"Condition source for agent {agent.id!r} must be listed in depends_on."
                    )
            elif source_index >= index:
                raise WorkflowValidationError(
                    f"Condition for agent {agent.id!r} must reference an earlier agent."
                )
