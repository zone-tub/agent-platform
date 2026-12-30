import pytest

from engine.persistence import WorkflowRepository
from engine.tools import Tool, ToolCall, ToolExecutor, ToolPermissions, ToolRegistry
from engine.tools.executor import (
    ToolInvocationRecoveryError,
    arguments_fingerprint,
    invocation_idempotency_key,
    tool_contract_fingerprint,
)


def _executor(handler):
    registry = ToolRegistry()
    registry.register(Tool("perform", "Perform an operation.", handler))
    return ToolExecutor(
        registry,
        ToolPermissions(frozenset({"perform"})),
    )


@pytest.mark.asyncio
async def test_tool_execution_is_recorded_and_succeeded_result_is_reused(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'ledger.db'}")
    calls = []
    executor = _executor(lambda value: calls.append(value) or {"done": value})
    arguments = {"value": 7}

    first = await executor.execute(
        agent_id="worker",
        call=ToolCall("perform", arguments),
        invocation_repository=repository,
        execution_id="execution-1",
        call_index=0,
    )
    second = await executor.execute(
        agent_id="worker",
        call=ToolCall("perform", arguments),
        invocation_repository=repository,
        execution_id="execution-1",
        call_index=0,
    )

    assert first.output == {"done": 7}
    assert second.output == {"done": 7}
    assert calls == [7]
    records = repository.list_tool_invocations("execution-1", "worker")
    assert len(records) == 1
    assert records[0]["status"] == "succeeded"
    assert records[0]["arguments_fingerprint"] == arguments_fingerprint(arguments)
    assert records[0]["idempotency_key"] == invocation_idempotency_key(
        "execution-1", "worker", 0
    )


@pytest.mark.asyncio
async def test_running_invocation_is_blocked_without_replaying_handler(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'running.db'}")
    prepared = repository.prepare_tool_invocation(
        "execution-1", "worker", 0, "perform",
        arguments_fingerprint({"value": 1}),
        tool_contract_fingerprint=tool_contract_fingerprint(
            Tool("perform", "Perform an operation.", lambda value: value)
        ),
        idempotency_key=invocation_idempotency_key("execution-1", "worker", 0),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    called = False

    def handler(value):
        nonlocal called
        called = True
        return value

    executor = _executor(handler)
    with pytest.raises(ToolInvocationRecoveryError, match="outcome is unknown"):
        await executor.execute(
            agent_id="worker",
            call=ToolCall("perform", {"value": 1}),
            invocation_repository=repository,
            execution_id="execution-1",
            call_index=0,
        )

    assert called is False


@pytest.mark.asyncio
async def test_handler_exception_is_persisted_and_not_replayed(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'failed.db'}")
    calls = []

    def handler(value):
        calls.append(value)
        raise RuntimeError("remote service timed out")

    executor = _executor(handler)
    with pytest.raises(RuntimeError, match="remote service timed out"):
        await executor.execute(
            agent_id="worker",
            call=ToolCall("perform", {"value": 2}),
            invocation_repository=repository,
            execution_id="execution-1",
            call_index=0,
        )

    with pytest.raises(ToolInvocationRecoveryError, match="previously failed"):
        await executor.execute(
            agent_id="worker",
            call=ToolCall("perform", {"value": 2}),
            invocation_repository=repository,
            execution_id="execution-1",
            call_index=0,
        )

    assert calls == [2]
    record = repository.list_tool_invocations("execution-1", "worker")[0]
    assert record["status"] == "failed"
    assert "remote service timed out" in record["error"]


@pytest.mark.asyncio
async def test_prepared_invocation_can_be_safely_started(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'prepared.db'}")
    args = {"value": "ready"}
    repository.prepare_tool_invocation(
        "execution-1", "worker", 3, "perform",
        arguments_fingerprint(args),
        tool_contract_fingerprint=tool_contract_fingerprint(
            Tool("perform", "Perform an operation.", lambda value: value.upper())
        ),
        idempotency_key=invocation_idempotency_key("execution-1", "worker", 3),
    )
    executor = _executor(lambda value: value.upper())

    result = await executor.execute(
        agent_id="worker",
        call=ToolCall("perform", args),
        invocation_repository=repository,
        execution_id="execution-1",
        call_index=3,
    )

    assert result.output == "READY"
    record = repository.list_tool_invocations("execution-1", "worker")[0]
    assert record["status"] == "succeeded"


def test_tool_argument_fingerprint_is_canonical():
    assert arguments_fingerprint({"a": 1, "b": 2}) == arguments_fingerprint(
        {"b": 2, "a": 1}
    )
    assert arguments_fingerprint({"a": 1}) != arguments_fingerprint({"a": "1"})


@pytest.mark.asyncio
async def test_idempotent_tool_retries_running_invocation_with_same_key(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'idempotent-running.db'}")
    arguments = {"document_id": "doc-9"}
    key = invocation_idempotency_key("execution-1", "publisher", 0)
    publish_tool = Tool(
        "publish", "Publish a document.", lambda document_id, request_key: {"published": document_id},
        supports_idempotency=True,
        idempotency_key_parameter="request_key",
        idempotency_retention_seconds=3600,
    )
    prepared = repository.prepare_tool_invocation(
        "execution-1", "publisher", 0, "publish",
        arguments_fingerprint(arguments),
        tool_contract_fingerprint=tool_contract_fingerprint(publish_tool),
        idempotency_key=key,
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    received_keys = []

    def publish(document_id, request_key):
        received_keys.append(request_key)
        return {"published": document_id}

    registry = ToolRegistry()
    registry.register(Tool(
        "publish", "Publish a document.", publish,
        supports_idempotency=True,
        idempotency_key_parameter="request_key",
        idempotency_retention_seconds=3600,
    ))
    executor = ToolExecutor(registry, ToolPermissions(frozenset({"publish"})))

    result = await executor.execute(
        agent_id="publisher",
        call=ToolCall("publish", arguments),
        invocation_repository=repository,
        execution_id="execution-1",
        call_index=0,
    )

    record = repository.get_tool_invocation(prepared["invocation_id"])
    assert result.output == {"published": "doc-9"}
    assert received_keys == [key]
    assert record["status"] == "succeeded"
    assert record["attempt_count"] == 2


@pytest.mark.asyncio
async def test_idempotent_tool_retries_failed_invocation_with_same_key(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'idempotent-failed.db'}")
    arguments = {"order_id": "order-4"}
    key = invocation_idempotency_key("execution-2", "checkout", 0)
    charge_tool = Tool(
        "charge", "Charge an order.", lambda order_id, idempotency_key: {"order": order_id},
        supports_idempotency=True,
        idempotency_key_parameter="idempotency_key",
        idempotency_retention_seconds=3600,
    )
    prepared = repository.prepare_tool_invocation(
        "execution-2", "checkout", 0, "charge",
        arguments_fingerprint(arguments),
        tool_contract_fingerprint=tool_contract_fingerprint(charge_tool),
        idempotency_key=key,
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    repository.fail_tool_invocation(prepared["invocation_id"], "connection lost")
    received_keys = []

    def charge(order_id, idempotency_key):
        received_keys.append(idempotency_key)
        return {"order": order_id, "charged": True}

    registry = ToolRegistry()
    registry.register(Tool(
        "charge", "Charge an order.", charge,
        supports_idempotency=True,
        idempotency_key_parameter="idempotency_key",
        idempotency_retention_seconds=3600,
    ))
    executor = ToolExecutor(registry, ToolPermissions(frozenset({"charge"})))

    result = await executor.execute(
        agent_id="checkout",
        call=ToolCall("charge", arguments),
        invocation_repository=repository,
        execution_id="execution-2",
        call_index=0,
    )

    record = repository.get_tool_invocation(prepared["invocation_id"])
    assert result.output == {"order": "order-4", "charged": True}
    assert received_keys == [key]
    assert record["status"] == "succeeded"
    assert record["attempt_count"] == 2


@pytest.mark.asyncio
async def test_idempotent_tool_requires_persistence_and_reserves_key_argument(tmp_path):
    registry = ToolRegistry()
    registry.register(Tool(
        "publish", "Publish.", lambda request_key: "done",
        supports_idempotency=True,
        idempotency_key_parameter="request_key",
        idempotency_retention_seconds=3600,
    ))
    executor = ToolExecutor(registry, ToolPermissions(frozenset({"publish"})))

    with pytest.raises(ValueError, match="requires durable invocation persistence"):
        await executor.execute(
            agent_id="publisher", call=ToolCall("publish", {})
        )

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'reserved-key.db'}")
    with pytest.raises(ValueError, match="reserved idempotency parameter"):
        await executor.execute(
            agent_id="publisher",
            call=ToolCall("publish", {"request_key": "attacker-controlled"}),
            invocation_repository=repository,
            execution_id="execution-3",
            call_index=0,
        )
    assert repository.list_tool_invocations("execution-3", "publisher") == ()


@pytest.mark.asyncio
async def test_idempotent_tool_refuses_retry_after_retention_window(tmp_path):
    from datetime import datetime, timedelta, timezone

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'expired-idempotency.db'}")
    arguments = {"document_id": "doc-old"}
    prepared = repository.prepare_tool_invocation(
        "execution-expired", "publisher", 0, "publish",
        arguments_fingerprint(arguments),
        tool_contract_fingerprint=tool_contract_fingerprint(
            Tool(
                "publish", "Publish a document.", lambda document_id, request_key: document_id,
                supports_idempotency=True,
                idempotency_key_parameter="request_key",
                idempotency_retention_seconds=60,
            )
        ),
        idempotency_key=invocation_idempotency_key(
            "execution-expired", "publisher", 0
        ),
        created_at=datetime.now(timezone.utc) - timedelta(hours=2),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    called = False

    def publish(document_id, request_key):
        nonlocal called
        called = True
        return document_id

    registry = ToolRegistry()
    registry.register(Tool(
        "publish", "Publish a document.", publish,
        supports_idempotency=True,
        idempotency_key_parameter="request_key",
        idempotency_retention_seconds=60,
    ))
    executor = ToolExecutor(registry, ToolPermissions(frozenset({"publish"})))

    with pytest.raises(ToolInvocationRecoveryError, match="retention window"):
        await executor.execute(
            agent_id="publisher",
            call=ToolCall("publish", arguments),
            invocation_repository=repository,
            execution_id="execution-expired",
            call_index=0,
        )

    assert called is False
    assert repository.get_tool_invocation(prepared["invocation_id"])["status"] == "running"


@pytest.mark.asyncio
async def test_approved_tool_invocation_is_linked_to_exact_approval_identity(tmp_path):
    import asyncio

    from engine.tools.approvals import ApprovalManager

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'approval-link.db'}")
    manager = ApprovalManager(repository)
    arguments = {"document_id": "doc-approval"}
    fingerprint = arguments_fingerprint(arguments)

    async def approval_handler(agent_id, tool_name, supplied_arguments, call_index):
        waiting = asyncio.create_task(
            manager.request(
                "execution-approved",
                agent_id,
                tool_name,
                supplied_arguments,
                call_index=call_index,
            )
        )
        for _ in range(100):
            requests = manager.list_for_execution("execution-approved")
            if requests:
                break
            await asyncio.sleep(0)
        assert len(requests) == 1
        manager.decide(requests[0].approval_id, True, decided_by="reviewer-1")
        assert await waiting is True
        return requests[0].approval_id

    registry = ToolRegistry()
    registry.register(
        Tool(
            "publish",
            "Publish a document.",
            lambda document_id: {"published": document_id},
            requires_approval=True,
        )
    )
    executor = ToolExecutor(registry, ToolPermissions(frozenset({"publish"})))
    result = await executor.execute(
        agent_id="publisher",
        call=ToolCall("publish", arguments),
        approval_handler=approval_handler,
        invocation_repository=repository,
        execution_id="execution-approved",
        call_index=4,
    )

    invocation = repository.list_tool_invocations("execution-approved", "publisher")[0]
    approval = manager.get(invocation["approval_id"])
    assert result.output == {"published": "doc-approval"}
    assert approval is not None
    assert approval.status == "approved"
    assert approval.call_index == 4
    assert approval.arguments_fingerprint == fingerprint
    assert invocation["approval_id"] == approval.approval_id

    async def approval_must_not_be_requested(*args):
        raise AssertionError("A saved invocation must reuse its existing approval.")

    replayed = await executor.execute(
        agent_id="publisher",
        call=ToolCall("publish", arguments),
        approval_handler=approval_must_not_be_requested,
        invocation_repository=repository,
        execution_id="execution-approved",
        call_index=4,
    )
    assert replayed.output == {"published": "doc-approval"}

    from dataclasses import replace
    from engine.tools.executor import ToolApprovalDenied

    repository.save_approval(replace(approval, status="rejected"))
    with pytest.raises(ToolApprovalDenied, match="matching approved authorization"):
        await executor.execute(
            agent_id="publisher",
            call=ToolCall("publish", arguments),
            approval_handler=approval_must_not_be_requested,
            invocation_repository=repository,
            execution_id="execution-approved",
            call_index=4,
        )

    with pytest.raises(ValueError, match="does not authorize this exact tool invocation"):
        repository.prepare_tool_invocation(
            "execution-approved",
            "publisher",
            5,
            "publish",
            arguments_fingerprint({"document_id": "different"}),
            approval_id=approval.approval_id,
        )
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_changed_tool_contract_version_blocks_invocation_replay(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'tool-contract-version.db'}")
    calls = []
    permissions = ToolPermissions(frozenset({"perform"}))

    first_registry = ToolRegistry()
    first_registry.register(Tool(
        "perform",
        "Perform an operation.",
        lambda value: calls.append(("v1", value)) or {"version": 1, "value": value},
        contract_version="1",
    ))
    first_executor = ToolExecutor(first_registry, permissions)
    first = await first_executor.execute(
        agent_id="worker",
        call=ToolCall("perform", {"value": "same"}),
        invocation_repository=repository,
        execution_id="contract-run",
        call_index=0,
    )
    assert first.output == {"version": 1, "value": "same"}

    second_registry = ToolRegistry()
    second_registry.register(Tool(
        "perform",
        "Perform an operation.",
        lambda value: calls.append(("v2", value)) or {"version": 2, "value": value},
        contract_version="2",
    ))
    second_executor = ToolExecutor(second_registry, permissions)

    with pytest.raises(ToolInvocationRecoveryError, match="contract differs"):
        await second_executor.execute(
            agent_id="worker",
            call=ToolCall("perform", {"value": "same"}),
            invocation_repository=repository,
            execution_id="contract-run",
            call_index=0,
        )

    assert calls == [("v1", "same")]
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_legacy_uncertain_invocation_without_contract_fingerprint_is_blocked(tmp_path):
    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'legacy-contract.db'}")
    prepared = repository.prepare_tool_invocation(
        "legacy-run", "worker", 0, "perform", arguments_fingerprint({"value": 1})
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    called = False

    def handler(value):
        nonlocal called
        called = True
        return value

    with pytest.raises(ToolInvocationRecoveryError, match="Legacy tool invocation"):
        await _executor(handler).execute(
            agent_id="worker",
            call=ToolCall("perform", {"value": 1}),
            invocation_repository=repository,
            execution_id="legacy-run",
            call_index=0,
        )
    assert called is False
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_stale_worker_cannot_start_a_prepared_tool_invocation(tmp_path):
    from datetime import datetime, timezone

    from engine.workflows.service import ExecutionSnapshot
    from engine.tools.executor import tool_contract_fingerprint

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'stale-worker-tool.db'}")
    execution_id = "stale-worker-run"
    repository.save_execution(
        ExecutionSnapshot(
            execution_id=execution_id,
            workflow_name="Stale worker",
            status="running",
            task="Run the tool.",
            started_at=datetime.now(timezone.utc),
            finished_at=None,
        ),
        {"name": "Stale worker", "agents": []},
        owner_id="owner",
    )
    assert repository.acquire_execution_lease(execution_id, "worker-a", 30) is True

    called = []

    def handler(value):
        called.append(value)
        return value

    tool = Tool("perform", "Perform an operation.", handler)
    prepared = repository.prepare_tool_invocation(
        execution_id,
        "worker",
        0,
        "perform",
        arguments_fingerprint({"value": 1}),
        tool_contract_fingerprint=tool_contract_fingerprint(tool),
        idempotency_key=invocation_idempotency_key(execution_id, "worker", 0),
    )
    repository.release_execution_lease(execution_id, "worker-a")
    assert repository.acquire_execution_lease(execution_id, "worker-b", 30) is True

    registry = ToolRegistry()
    registry.register(tool)
    executor = ToolExecutor(registry, ToolPermissions(frozenset({"perform"})))
    with pytest.raises(ToolInvocationRecoveryError, match="worker lease is not valid"):
        await executor.execute(
            agent_id="worker",
            call=ToolCall("perform", {"value": 1}),
            invocation_repository=repository,
            execution_id=execution_id,
            call_index=0,
            lease_worker_id="worker-a",
        )

    assert called == []
    assert repository.get_tool_invocation(prepared["invocation_id"])["status"] == "prepared"
    repository.release_execution_lease(execution_id, "worker-b")
    repository.engine.dispose()
