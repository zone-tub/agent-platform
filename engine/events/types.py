from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


@dataclass(frozen=True, slots=True)
class RuntimeEvent:
    name: str
    timestamp: datetime = field(default_factory=lambda: datetime.now(timezone.utc))
    workflow_id: str | None = None
    agent_id: str | None = None
    data: dict[str, Any] = field(default_factory=dict)
