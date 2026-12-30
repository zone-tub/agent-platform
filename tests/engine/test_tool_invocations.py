from datetime import datetime, timezone

import pytest

from engine.persistence import WorkflowRepository


def test_tool_invocation_lifecycle_is_durable_and_ordered(tmp_path):
    database_url = f"sqlite:///{tmp_path / 'tool-invocations.db'}"
    repository = WorkflowRepository(database_url)
    fingerprint = "a" * 64

    prepared = repository.prepare_tool_invocation(
        "execution-1", "agent-1", 0, "search", fingerprint,
        idempotency_key="execution-1:agent-1:0",
    )
    assert prepared["status"] == "prepared"
    assert prepared["output"] is None

    # Preparing the same call position is idempotent and returns the same record.
    repeated = repository.prepare_tool_invocation(
        "execution-1", "agent-1", 0, "search", fingerprint,
        idempotency_key="execution-1:agent-1:0",
    )
    assert repeated["invocation_id"] == prepared["invocation_id"]

    with pytest.raises(ValueError, match="different identity"):
        repository.prepare_tool_invocation(
            "execution-1", "agent-1", 0, "delete", fingerprint,
            idempotency_key="execution-1:agent-1:0",
        )

    started_at = datetime(2026, 12, 31, tzinfo=timezone.utc)
    running = repository.mark_tool_invocation_running(
        prepared["invocation_id"], started_at
    )
    assert running["status"] == "running"
    assert running["started_at"] == started_at

    completed_at = datetime(2026, 12, 31, 0, 1, tzinfo=timezone.utc)
    succeeded = repository.complete_tool_invocation(
        prepared["invocation_id"], {"matches": ["one", "two"]}, completed_at
    )
    assert succeeded["status"] == "succeeded"
    assert succeeded["output"] == {"matches": ["one", "two"]}
    assert succeeded["finished_at"] == completed_at

    # A terminal invocation cannot be started or completed a second time.
    with pytest.raises(ValueError, match="Cannot start"):
        repository.mark_tool_invocation_running(prepared["invocation_id"])
    with pytest.raises(ValueError, match="Cannot complete"):
        repository.complete_tool_invocation(prepared["invocation_id"], "again")

    second = repository.prepare_tool_invocation(
        "execution-1", "agent-1", 1, "lookup", "b" * 64
    )
    repository.mark_tool_invocation_running(second["invocation_id"])
    failed = repository.fail_tool_invocation(second["invocation_id"], "provider unavailable")
    assert failed["status"] == "failed"
    assert failed["error"] == "provider unavailable"

    listed = repository.list_tool_invocations("execution-1", "agent-1")
    assert [item["call_index"] for item in listed] == [0, 1]
    assert [item["status"] for item in listed] == ["succeeded", "failed"]

    # Records survive repository recreation.
    reopened = WorkflowRepository(database_url)
    persisted = reopened.get_tool_invocation(prepared["invocation_id"])
    assert persisted is not None
    assert persisted["output"] == {"matches": ["one", "two"]}


def test_tool_invocation_validates_position_and_fingerprint(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'validation.db'}")

    with pytest.raises(ValueError, match="call_index"):
        repository.prepare_tool_invocation("run", "agent", -1, "search", "a" * 64)
    with pytest.raises(ValueError, match="SHA-256"):
        repository.prepare_tool_invocation("run", "agent", 0, "search", "not-a-digest")


def test_tool_invocation_transitions_require_prepared_then_running(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'transitions.db'}")

    with pytest.raises(KeyError, match="Unknown tool invocation"):
        repository.mark_tool_invocation_running("missing")

    prepared = repository.prepare_tool_invocation(
        "run", "agent", 0, "search", "c" * 64
    )
    with pytest.raises(ValueError, match="Cannot complete"):
        repository.complete_tool_invocation(prepared["invocation_id"], "too early")
    with pytest.raises(ValueError, match="Cannot fail"):
        repository.fail_tool_invocation(prepared["invocation_id"], "too early")


