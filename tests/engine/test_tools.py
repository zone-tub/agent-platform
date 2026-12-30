import pytest

from engine.tools import (
    Tool,
    ToolApprovalDenied,
    ToolCall,
    ToolExecutor,
    ToolPermissionError,
    ToolPermissions,
    ToolRegistry,
)


@pytest.mark.asyncio
async def test_registered_tool_executes_and_returns_result():
    registry = ToolRegistry()
    registry.register(
        Tool(
            name="add",
            description="Add two numbers.",
            handler=lambda left, right: left + right,
        )
    )
    executor = ToolExecutor(
        registry,
        ToolPermissions(allowed_tools=frozenset({"add"})),
    )

    result = await executor.execute(
        agent_id="calculator",
        call=ToolCall("add", {"left": 4, "right": 7}),
    )

    assert result.tool_name == "add"
    assert result.output == 11


@pytest.mark.asyncio
async def test_async_tool_is_supported():
    async def lookup(key):
        return {"key": key}

    registry = ToolRegistry()
    registry.register(Tool("lookup", "Look up a key.", lookup))
    executor = ToolExecutor(
        registry,
        ToolPermissions(allowed_tools=frozenset({"lookup"})),
    )

    result = await executor.execute(
        agent_id="researcher",
        call=ToolCall("lookup", {"key": "alpha"}),
    )

    assert result.output == {"key": "alpha"}


@pytest.mark.asyncio
async def test_agent_cannot_use_tool_outside_allowlist():
    registry = ToolRegistry()
    registry.register(Tool("delete_file", "Delete a file.", lambda path: path))
    executor = ToolExecutor(
        registry,
        ToolPermissions(allowed_tools=frozenset()),
    )

    with pytest.raises(ToolPermissionError):
        await executor.execute(
            agent_id="writer",
            call=ToolCall("delete_file", {"path": "notes.txt"}),
        )


@pytest.mark.asyncio
async def test_sensitive_tool_requires_explicit_approval():
    requests = []

    async def approve(agent_id, tool_name, arguments):
        requests.append((agent_id, tool_name, arguments))
        return True

    registry = ToolRegistry()
    registry.register(
        Tool(
            name="send_email",
            description="Send an email.",
            handler=lambda recipient: f"sent to {recipient}",
            requires_approval=True,
        )
    )
    executor = ToolExecutor(
        registry,
        ToolPermissions(allowed_tools=frozenset({"send_email"})),
        approval_handler=approve,
    )

    result = await executor.execute(
        agent_id="assistant",
        call=ToolCall("send_email", {"recipient": "team@example.com"}),
    )

    assert result.output == "sent to team@example.com"
    assert requests == [
        ("assistant", "send_email", {"recipient": "team@example.com"})
    ]


@pytest.mark.asyncio
async def test_sensitive_tool_is_blocked_without_approval_handler():
    registry = ToolRegistry()
    registry.register(
        Tool("publish", "Publish content.", lambda: "published", requires_approval=True)
    )
    executor = ToolExecutor(
        registry,
        ToolPermissions(allowed_tools=frozenset({"publish"})),
    )

    with pytest.raises(ToolApprovalDenied):
        await executor.execute(
            agent_id="publisher",
            call=ToolCall("publish"),
        )


@pytest.mark.asyncio
async def test_denied_approval_prevents_tool_execution():
    called = False

    def publish():
        nonlocal called
        called = True

    async def deny(agent_id, tool_name, arguments):
        return False

    registry = ToolRegistry()
    registry.register(Tool("publish", "Publish content.", publish, requires_approval=True))
    executor = ToolExecutor(
        registry,
        ToolPermissions(allowed_tools=frozenset({"publish"})),
        approval_handler=deny,
    )

    with pytest.raises(ToolApprovalDenied):
        await executor.execute(
            agent_id="publisher",
            call=ToolCall("publish"),
        )

    assert called is False


def test_duplicate_tool_names_are_rejected():
    registry = ToolRegistry()
    registry.register(Tool("search", "Search.", lambda query: query))

    with pytest.raises(ValueError, match="already registered"):
        registry.register(Tool("search", "Another search.", lambda query: query))


def test_idempotent_tool_registration_requires_valid_handler_key_parameter():
    registry = ToolRegistry()
    with pytest.raises(ValueError, match="must declare"):
        registry.register(Tool(
            "publish", "Publish.", lambda document_id: document_id,
            supports_idempotency=True,
        ))

    with pytest.raises(ValueError, match="positive idempotency_retention_seconds"):
        registry.register(Tool(
            "publish", "Publish.", lambda document_id, request_key: document_id,
            supports_idempotency=True,
            idempotency_key_parameter="request_key",
        ))

    with pytest.raises(ValueError, match="must accept the idempotency-key parameter"):
        registry.register(Tool(
            "publish", "Publish.", lambda document_id: document_id,
            supports_idempotency=True,
            idempotency_key_parameter="request_key",
            idempotency_retention_seconds=3600,
        ))

    with pytest.raises(ValueError, match="requires supports_idempotency"):
        registry.register(Tool(
            "publish", "Publish.", lambda document_id: document_id,
            idempotency_key_parameter="request_key",
        ))


def test_idempotent_tool_registration_accepts_keyword_handler_parameter():
    registry = ToolRegistry()
    registry.register(Tool(
        "publish", "Publish.", lambda document_id, *, request_key: document_id,
        supports_idempotency=True,
        idempotency_key_parameter="request_key",
        idempotency_retention_seconds=3600,
    ))
    assert registry.get("publish").supports_idempotency is True


def test_tool_contract_version_must_be_non_empty():
    registry = ToolRegistry()
    with pytest.raises(ValueError, match="contract_version"):
        registry.register(
            Tool("search", "Search.", lambda query: query, contract_version="  ")
        )
