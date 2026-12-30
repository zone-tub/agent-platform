import pytest

from engine.persistence import WorkflowRepository


def test_agent_transcript_is_ordered_and_idempotent(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'transcript.db'}")
    user = {"role": "user", "content": "Research the topic."}
    assistant = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "call-1",
            "type": "function",
            "function": {"name": "lookup", "arguments": '{"query":"topic"}'},
        }],
    }
    tool = {"role": "tool", "tool_call_id": "call-1", "content": '{"result":"found"}'}

    first = repository.append_agent_transcript_message(
        "run-1", "researcher", 0, 0, user
    )
    repeated = repository.append_agent_transcript_message(
        "run-1", "researcher", 0, 0, user
    )
    repository.append_agent_transcript_message("run-1", "researcher", 0, 1, assistant)
    repository.append_agent_transcript_message("run-1", "researcher", 0, 2, tool)

    assert repeated["transcript_id"] == first["transcript_id"]
    records = repository.list_agent_transcript("run-1", "researcher", 0)
    assert [item["sequence"] for item in records] == [0, 1, 2]
    assert [item["message"]["role"] for item in records] == [
        "user", "assistant", "tool"
    ]

    reopened = WorkflowRepository(f"sqlite:///{tmp_path / 'transcript.db'}")
    assert reopened.list_agent_transcript("run-1", "researcher", 0) == records


def test_agent_transcript_rejects_changed_content_at_existing_position(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'conflict.db'}")
    repository.append_agent_transcript_message(
        "run-1", "researcher", 0, 0, {"role": "user", "content": "first"}
    )

    with pytest.raises(ValueError, match="different message content"):
        repository.append_agent_transcript_message(
            "run-1", "researcher", 0, 0,
            {"role": "user", "content": "changed"},
        )


def test_agent_transcript_attempts_are_separate_and_positions_validated(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'attempts.db'}")
    repository.append_agent_transcript_message(
        "run-1", "researcher", 0, 0, {"role": "assistant", "content": "attempt 0"}
    )
    repository.append_agent_transcript_message(
        "run-1", "researcher", 1, 0, {"role": "assistant", "content": "attempt 1"}
    )

    assert repository.list_agent_transcript("run-1", "researcher", 0)[0]["message"]["content"] == "attempt 0"
    assert repository.list_agent_transcript("run-1", "researcher", 1)[0]["message"]["content"] == "attempt 1"

    with pytest.raises(ValueError, match="attempt_index"):
        repository.list_agent_transcript("run-1", "researcher", -1)
    with pytest.raises(ValueError, match="sequence"):
        repository.append_agent_transcript_message(
            "run-1", "researcher", 0, -1, {"role": "user", "content": "bad"}
        )
