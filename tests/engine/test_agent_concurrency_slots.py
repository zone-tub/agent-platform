from datetime import datetime, timedelta, timezone

import pytest

from engine.persistence import WorkflowRepository


def test_expired_agent_slot_can_be_reclaimed_by_another_worker(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'expired-agent-slot.db'}")
    repository.ensure_agent_concurrency_slots(1)
    now = datetime.now(timezone.utc)

    assert repository.acquire_execution_lease(
        "execution-a", "worker-a", 1, now=now
    )
    slot = repository.acquire_agent_slot(
        "execution-a", "agent-a", "worker-a", 1, now=now
    )
    assert slot == 0

    later = now + timedelta(seconds=2)
    assert repository.acquire_execution_lease(
        "execution-b", "worker-b", 10, now=later
    )
    reclaimed = repository.acquire_agent_slot(
        "execution-b", "agent-b", "worker-b", 10, now=later
    )

    assert reclaimed == slot
    active = repository.list_agent_slots()
    assert active == (
        {
            "slot_number": 0,
            "execution_id": "execution-b",
            "agent_id": "agent-b",
            "worker_id": "worker-b",
            "heartbeat_at": later,
            "expires_at": later + timedelta(seconds=10),
        },
    )
    repository.engine.dispose()


def test_agent_slot_pool_requires_a_consistent_capacity(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'agent-slot-capacity.db'}")
    repository.ensure_agent_concurrency_slots(3)
    with pytest.raises(ValueError, match="same cluster-wide limit"):
        repository.ensure_agent_concurrency_slots(2)
    assert len(repository.list_agent_slots()) == 3
    repository.engine.dispose()
