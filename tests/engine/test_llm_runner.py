import httpx
import pytest

from engine.agents import Agent, AgentContext, LLMRunner
from engine.providers import OpenAICompatibleProvider, ProviderError


@pytest.mark.asyncio
async def test_provider_sends_chat_completion_request():
    seen = {}

    async def handler(request):
        seen["url"] = str(request.url)
        seen["payload"] = await request.aread()
        return httpx.Response(
            200,
            json={"choices": [{"message": {"content": "Research complete."}}], "usage": {"prompt_tokens": 11, "completion_tokens": 7, "total_tokens": 18}},
        )

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://localhost:11434/v1",
        client=client,
    )

    result = await provider.generate(
        model="test-model",
        system_prompt="Research carefully.",
        messages=[{"role": "user", "content": "Find recent papers."}],
    )

    assert result == "Research complete."
    assert seen["url"] == "http://localhost:11434/v1/chat/completions"
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_parses_token_usage():
    async def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "Done."}}],
            "usage": {"prompt_tokens": 12, "completion_tokens": 8, "total_tokens": 20},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(client=client)
    response = await provider.complete(
        model="test-model",
        system_prompt="Do the task.",
        messages=[{"role": "user", "content": "Hello"}],
    )

    assert response.usage.prompt_tokens == 12
    assert response.usage.completion_tokens == 8
    assert response.usage.total_tokens == 20
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_ignores_invalid_or_missing_usage():
    async def handler(request):
        return httpx.Response(200, json={
            "choices": [{"message": {"content": "Done."}}],
            "usage": {"prompt_tokens": True, "completion_tokens": -1},
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(client=client)
    response = await provider.complete(
        model="test-model",
        system_prompt="Do the task.",
        messages=[{"role": "user", "content": "Hello"}],
    )

    assert response.usage is None
    await client.aclose()


@pytest.mark.asyncio
async def test_provider_reports_invalid_response():
    async def handler(request):
        return httpx.Response(200, json={"choices": []})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(client=client)

    with pytest.raises(ProviderError, match="unexpected response"):
        await provider.generate(
            model="test-model",
            system_prompt="Do the task.",
            messages=[{"role": "user", "content": "Hello"}],
        )

    await client.aclose()


@pytest.mark.asyncio
async def test_llm_runner_uses_agent_model_override():
    class FakeProvider:
        def __init__(self):
            self.model = None

        async def generate(self, *, model, system_prompt, messages, **options):
            self.model = model
            assert system_prompt == "Summarize the findings."
            assert "Find three useful sources." in messages[0]["content"]
            return "Summary ready."

    provider = FakeProvider()
    runner = LLMRunner(provider, default_model="default-model")
    agent = Agent(
        id="writer",
        name="Writer",
        instructions="Summarize the findings.",
        model="writer-model",
    )

    result = await runner.run(
        agent,
        AgentContext(task="Find three useful sources."),
    )

    assert provider.model == "writer-model"
    assert result.output == "Summary ready."


@pytest.mark.asyncio
async def test_llm_runner_captures_usage_without_tools():
    from engine.providers.base import ProviderResponse, ProviderUsage

    class UsageProvider:
        async def complete(self, **kwargs):
            return ProviderResponse(
                content="Research complete.",
                usage=ProviderUsage(prompt_tokens=15, completion_tokens=9, total_tokens=24),
            )

    runner = LLMRunner(UsageProvider(), "test-model")
    result = await runner.run(
        Agent("researcher", "Researcher", "Research carefully."),
        AgentContext("Research agent frameworks."),
    )

    assert result.output == "Research complete."
    assert result.usage == {
        "prompt_tokens": 15,
        "completion_tokens": 9,
        "total_tokens": 24,
    }


@pytest.mark.asyncio
async def test_provider_parses_tool_calls_and_sends_tool_schema():
    seen = {}

    async def handler(request):
        import json
        seen["payload"] = json.loads(await request.aread())
        return httpx.Response(200, json={"choices": [{"message": {
            "content": None,
            "tool_calls": [{"id": "call-1", "type": "function", "function": {
                "name": "lookup", "arguments": '{"query":"agents"}'
            }}],
        }}]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(client=client)
    response = await provider.complete(
        model="test-model",
        system_prompt="Use tools.",
        messages=[{"role": "user", "content": "Search."}],
        tools=[{"type": "function", "function": {"name": "lookup"}}],
    )

    assert response.tool_calls[0].name == "lookup"
    assert response.tool_calls[0].arguments == {"query": "agents"}
    assert seen["payload"]["tool_choice"] == "auto"
    await client.aclose()


@pytest.mark.asyncio
async def test_llm_runner_executes_tool_then_returns_final_answer():
    from engine.providers.base import ProviderResponse, ProviderToolCall
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    class ToolProvider:
        def __init__(self):
            self.round = 0
            self.messages = []

        async def complete(self, *, model, system_prompt, messages, tools):
            self.messages.append(messages.copy())
            self.round += 1
            if self.round == 1:
                from engine.providers.base import ProviderUsage
                return ProviderResponse(
                    tool_calls=(ProviderToolCall(
                        id="call-1", name="lookup", arguments={"query": "weather"}
                    ),),
                    usage=ProviderUsage(prompt_tokens=10, completion_tokens=2, total_tokens=12),
                )
            from engine.providers.base import ProviderUsage
            return ProviderResponse(
                content="The tool returned sunny.",
                usage=ProviderUsage(prompt_tokens=14, completion_tokens=5, total_tokens=19),
            )

    registry = ToolRegistry()
    registry.register(Tool(
        name="lookup",
        description="Look up information.",
        handler=lambda query: {"result": f"{query}: sunny"},
        parameters={"type": "object", "properties": {"query": {"type": "string"}}},
    ))
    permissions = ToolPermissions(frozenset({"lookup"}))
    executor = ToolExecutor(registry, permissions)
    provider = ToolProvider()
    runner = LLMRunner(
        provider,
        "test-model",
        tool_registry=registry,
        tool_executor=executor,
        permissions=permissions,
    )
    agent = Agent("researcher", "Researcher", "Use tools carefully.", tools=("lookup",))

    result = await runner.run(agent, AgentContext("Find the weather."))

    assert result.output == "The tool returned sunny."
    assert result.usage == {
        "prompt_tokens": 24,
        "completion_tokens": 7,
        "total_tokens": 31,
    }
    assert provider.round == 2
    assert provider.messages[1][-1]["role"] == "tool"
    assert "sunny" in provider.messages[1][-1]["content"]


@pytest.mark.asyncio
async def test_llm_runner_does_not_expose_unpermitted_agent_tool():
    from engine.providers.base import ProviderResponse, ProviderToolCall
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    class ToolProvider:
        async def complete(self, **kwargs):
            return ProviderResponse(tool_calls=(ProviderToolCall(
                id="call-1", name="lookup", arguments={}
            ),))

    registry = ToolRegistry()
    registry.register(Tool("lookup", "Lookup", lambda: "secret"))
    permissions = ToolPermissions(frozenset())
    runner = LLMRunner(
        ToolProvider(), "test-model", tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions), permissions=permissions,
    )
    agent = Agent("researcher", "Researcher", "Do research.", tools=("lookup",))

    with pytest.raises(PermissionError, match="no permitted registered tools"):
        await runner.run(agent, AgentContext("Search."))


@pytest.mark.asyncio
async def test_llm_runner_persists_tool_transcript_before_and_after_execution(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse, ProviderToolCall
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'runner-transcript.db'}")
    observed = []

    class ToolProvider:
        def __init__(self):
            self.round = 0

        async def complete(self, **kwargs):
            self.round += 1
            if self.round == 1:
                return ProviderResponse(tool_calls=(ProviderToolCall(
                    id="provider-call-1",
                    name="lookup",
                    arguments={"query": "durability"},
                ),))
            return ProviderResponse(content="Found the result.")

    def lookup(query):
        transcript = repository.list_agent_transcript("run-1", "researcher", 0)
        observed.append([item["message"]["role"] for item in transcript])
        return {"result": query}

    registry = ToolRegistry()
    registry.register(Tool("lookup", "Look up information.", lookup))
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        ToolProvider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    context = AgentContext("Research durability.")
    context.state["tool_invocation_repository"] = repository
    context.state["execution_id"] = "run-1"
    context.state["_agent_attempt"] = 0

    result = await runner.run(
        Agent("researcher", "Researcher", "Use tools.", tools=("lookup",)),
        context,
    )

    transcript = repository.list_agent_transcript("run-1", "researcher", 0)
    assert result.output == "Found the result."
    assert observed == [["user", "assistant"]]
    assert [item["message"]["role"] for item in transcript] == [
        "user", "assistant", "tool", "assistant"
    ]
    assert transcript[1]["message"]["tool_calls"][0]["function"]["name"] == "lookup"
    assert "durability" in transcript[2]["message"]["content"]


@pytest.mark.asyncio
async def test_llm_runner_replays_saved_tool_call_without_repeating_succeeded_side_effect(tmp_path):
    import json

    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import arguments_fingerprint, invocation_idempotency_key, tool_contract_fingerprint, tool_contract_fingerprint

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'transcript-replay.db'}")
    execution_id = "replay-execution"
    agent_id = "researcher"
    task = "Research durability."
    initial_message = {
        "role": "user",
        "content": (
            f"Task:\n{task}\n\n"
            "Previous workflow output:\nNo previous output.\n\n"
            "All completed agent outputs (JSON):\n{}"
        ),
    }
    assistant_message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "saved-call-1",
            "type": "function",
            "function": {
                "name": "lookup",
                "arguments": json.dumps({"query": "durability"}),
            },
        }],
    }
    repository.append_agent_transcript_message(
        execution_id, agent_id, 0, 0, initial_message
    )
    repository.append_agent_transcript_message(
        execution_id, agent_id, 0, 1, assistant_message
    )
    prepared = repository.prepare_tool_invocation(
        execution_id,
        agent_id,
        0,
        "lookup",
        arguments_fingerprint({"query": "durability"}),
        idempotency_key=invocation_idempotency_key(execution_id, agent_id, 0),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    repository.complete_tool_invocation(
        prepared["invocation_id"], {"result": "durability found"}
    )

    handler_calls = []

    class ResumeProvider:
        def __init__(self):
            self.messages = None

        async def complete(self, *, messages, **kwargs):
            self.messages = messages
            return ProviderResponse(content="Recovery complete.")

    provider = ResumeProvider()
    registry = ToolRegistry()
    registry.register(
        Tool("lookup", "Look up information.", lambda query: handler_calls.append(query))
    )
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        provider,
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    context = AgentContext(task)
    context.state.update({
        "tool_invocation_repository": repository,
        "execution_id": execution_id,
        "_agent_attempt": 0,
        "resume_tool_transcript": True,
    })

    result = await runner.run(
        Agent(agent_id, "Researcher", "Use tools.", tools=("lookup",)),
        context,
    )

    assert result.output == "Recovery complete."
    assert handler_calls == []
    assert [message["role"] for message in provider.messages] == [
        "user", "assistant", "tool"
    ]
    assert json.loads(provider.messages[-1]["content"]) == {
        "result": "durability found"
    }
    transcript = repository.list_agent_transcript(execution_id, agent_id, 0)
    assert [item["message"]["role"] for item in transcript] == [
        "user", "assistant", "tool", "assistant"
    ]
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_llm_runner_returns_saved_final_response_without_calling_provider(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'completed-transcript.db'}")
    task = "Finish the saved task."
    initial_message = {
        "role": "user",
        "content": (
            f"Task:\n{task}\n\n"
            "Previous workflow output:\nNo previous output.\n\n"
            "All completed agent outputs (JSON):\n{}"
        ),
    }
    repository.append_agent_transcript_message(
        "completed-run", "writer", 0, 0, initial_message
    )
    repository.append_agent_transcript_message(
        "completed-run",
        "writer",
        0,
        1,
        {"role": "assistant", "content": "Already completed."},
    )

    class NeverCalledProvider:
        async def complete(self, **kwargs):
            raise AssertionError("Provider must not be called for a saved final response.")

    registry = ToolRegistry()
    registry.register(Tool("lookup", "Lookup", lambda: "unused"))
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        NeverCalledProvider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    context = AgentContext(task)
    context.state.update({
        "tool_invocation_repository": repository,
        "execution_id": "completed-run",
        "_agent_attempt": 0,
        "resume_tool_transcript": True,
    })

    result = await runner.run(
        Agent("writer", "Writer", "Write.", tools=("lookup",)),
        context,
    )

    assert result.output == "Already completed."
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_llm_runner_rejects_transcript_for_different_agent_input(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'mismatched-transcript.db'}")
    repository.append_agent_transcript_message(
        "mismatch-run",
        "writer",
        0,
        0,
        {"role": "user", "content": "A different saved task."},
    )

    class NeverCalledProvider:
        async def complete(self, **kwargs):
            raise AssertionError("Provider must not be called for mismatched transcript input.")

    registry = ToolRegistry()
    registry.register(Tool("lookup", "Lookup", lambda: "unused"))
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        NeverCalledProvider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    context = AgentContext("The current task.")
    context.state.update({
        "tool_invocation_repository": repository,
        "execution_id": "mismatch-run",
        "_agent_attempt": 0,
        "resume_tool_transcript": True,
    })

    with pytest.raises(RuntimeError, match="does not match the current agent input"):
        await runner.run(
            Agent("writer", "Writer", "Write.", tools=("lookup",)),
            context,
        )
    repository.engine.dispose()


def _saved_tool_call_transcript(repository, execution_id, agent_id, task, tool_name, arguments):
    import json

    initial_message = {
        "role": "user",
        "content": (
            f"Task:\n{task}\n\n"
            "Previous workflow output:\nNo previous output.\n\n"
            "All completed agent outputs (JSON):\n{}"
        ),
    }
    assistant_message = {
        "role": "assistant",
        "content": None,
        "tool_calls": [{
            "id": "crash-call-1",
            "type": "function",
            "function": {
                "name": tool_name,
                "arguments": json.dumps(arguments),
            },
        }],
    }
    repository.append_agent_transcript_message(
        execution_id, agent_id, 0, 0, initial_message
    )
    repository.append_agent_transcript_message(
        execution_id, agent_id, 0, 1, assistant_message
    )


@pytest.mark.asyncio
async def test_replay_executes_call_saved_before_invocation_was_prepared(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'before-prepare.db'}")
    _saved_tool_call_transcript(
        repository, "before-prepare", "worker", "Run the saved operation.",
        "perform", {"value": "safe"},
    )
    calls = []

    class Provider:
        async def complete(self, *, messages, **kwargs):
            assert messages[-1]["role"] == "tool"
            return ProviderResponse(content="Recovered safely.")

    registry = ToolRegistry()
    registry.register(Tool("perform", "Perform work.", lambda value: calls.append(value) or {"value": value}))
    permissions = ToolPermissions(frozenset({"perform"}))
    runner = LLMRunner(
        Provider(), "test-model", tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions), permissions=permissions,
    )
    context = AgentContext("Run the saved operation.")
    context.state.update({
        "tool_invocation_repository": repository,
        "execution_id": "before-prepare",
        "_agent_attempt": 0,
        "resume_tool_transcript": True,
    })

    result = await runner.run(
        Agent("worker", "Worker", "Perform it.", tools=("perform",)),
        context,
    )

    assert result.output == "Recovered safely."
    assert calls == ["safe"]
    invocation = repository.list_tool_invocations("before-prepare", "worker")[0]
    assert invocation["status"] == "succeeded"
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_crash_after_handler_before_result_persistence_blocks_non_idempotent_replay(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import ToolInvocationRecoveryError

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'crash-after-handler.db'}")
    _saved_tool_call_transcript(
        repository, "crash-after-handler", "worker", "Perform the operation.",
        "perform", {"value": "once"},
    )
    calls = []
    complete = repository.complete_tool_invocation

    def fail_result_persistence(*args, **kwargs):
        raise OSError("simulated crash before result persistence")

    repository.complete_tool_invocation = fail_result_persistence
    registry = ToolRegistry()
    registry.register(Tool(
        "perform", "Perform work.",
        lambda value: calls.append(value) or {"value": value},
    ))
    permissions = ToolPermissions(frozenset({"perform"}))
    class NeverCalledProvider:
        async def complete(self, **kwargs):
            raise AssertionError("The model must not be called before the missing tool result is reconciled.")

    runner = LLMRunner(
        NeverCalledProvider(), "test-model", tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions), permissions=permissions,
    )

    def make_context():
        context = AgentContext("Perform the operation.")
        context.state.update({
            "tool_invocation_repository": repository,
            "execution_id": "crash-after-handler",
            "_agent_attempt": 0,
            "resume_tool_transcript": True,
        })
        return context

    with pytest.raises(OSError, match="simulated crash"):
        await runner.run(
            Agent("worker", "Worker", "Perform it.", tools=("perform",)),
            make_context(),
        )
    assert calls == ["once"]
    invocation = repository.list_tool_invocations("crash-after-handler", "worker")[0]
    assert invocation["status"] == "running"

    repository.complete_tool_invocation = complete
    from engine.agents.llm_runner import ToolTranscriptRecoveryError

    with pytest.raises(ToolTranscriptRecoveryError, match="no idempotency contract"):
        await runner.run(
            Agent("worker", "Worker", "Perform it.", tools=("perform",)),
            make_context(),
        )
    assert calls == ["once"]
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_crash_after_idempotent_side_effect_retries_with_same_key(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'crash-idempotent.db'}")
    _saved_tool_call_transcript(
        repository, "crash-idempotent", "publisher", "Publish the document.",
        "publish", {"document_id": "doc-42"},
    )
    side_effects = {}
    received_keys = []
    complete = repository.complete_tool_invocation

    def fail_first_result_persistence(*args, **kwargs):
        raise OSError("simulated crash after external success")

    repository.complete_tool_invocation = fail_first_result_persistence

    def publish(document_id, request_key):
        received_keys.append(request_key)
        if request_key not in side_effects:
            side_effects[request_key] = {"published": document_id}
        return side_effects[request_key]

    registry = ToolRegistry()
    registry.register(Tool(
        "publish",
        "Publish a document.",
        publish,
        supports_idempotency=True,
        idempotency_key_parameter="request_key",
        idempotency_retention_seconds=3600,
    ))
    permissions = ToolPermissions(frozenset({"publish"}))

    class Provider:
        async def complete(self, *, messages, **kwargs):
            assert messages[-1]["role"] == "tool"
            return ProviderResponse(content="Published after recovery.")

    runner = LLMRunner(
        Provider(), "test-model", tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions), permissions=permissions,
    )

    def make_context():
        context = AgentContext("Publish the document.")
        context.state.update({
            "tool_invocation_repository": repository,
            "execution_id": "crash-idempotent",
            "_agent_attempt": 0,
            "resume_tool_transcript": True,
        })
        return context

    with pytest.raises(OSError, match="simulated crash"):
        await runner.run(
            Agent("publisher", "Publisher", "Publish.", tools=("publish",)),
            make_context(),
        )
    assert len(side_effects) == 1
    invocation = repository.list_tool_invocations("crash-idempotent", "publisher")[0]
    assert invocation["status"] == "running"

    repository.complete_tool_invocation = complete
    result = await runner.run(
        Agent("publisher", "Publisher", "Publish.", tools=("publish",)),
        make_context(),
    )

    assert result.output == "Published after recovery."
    assert len(received_keys) == 2
    assert received_keys[0] == received_keys[1]
    assert len(side_effects) == 1
    invocation = repository.list_tool_invocations("crash-idempotent", "publisher")[0]
    assert invocation["status"] == "succeeded"
    assert invocation["attempt_count"] == 2
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_llm_runner_rejects_saved_tool_result_without_invocation_record(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'orphan-tool-result.db'}")
    task = "Verify the saved tool result."
    _saved_tool_call_transcript(
        repository, "orphan-result", "worker", task,
        "lookup", {"query": "verified"},
    )
    repository.append_agent_transcript_message(
        "orphan-result",
        "worker",
        0,
        2,
        {
            "role": "tool",
            "tool_call_id": "crash-call-1",
            "content": '{"result": "claimed"}',
        },
    )

    class NeverCalledProvider:
        async def complete(self, **kwargs):
            raise AssertionError("An orphaned tool result must fail before model continuation.")

    registry = ToolRegistry()
    registry.register(Tool("lookup", "Lookup.", lambda query: {"result": query}))
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        NeverCalledProvider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    context = AgentContext(task)
    context.state.update({
        "tool_invocation_repository": repository,
        "execution_id": "orphan-result",
        "_agent_attempt": 0,
        "resume_tool_transcript": True,
    })

    with pytest.raises(RuntimeError, match="without a durable invocation"):
        await runner.run(
            Agent("worker", "Worker", "Verify.", tools=("lookup",)),
            context,
        )
    repository.engine.dispose()


@pytest.mark.asyncio
async def test_llm_runner_accepts_saved_tool_result_only_when_ledger_matches(tmp_path):
    import json

    from engine.persistence import WorkflowRepository
    from engine.providers.base import ProviderResponse
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import arguments_fingerprint, invocation_idempotency_key, tool_contract_fingerprint

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'verified-tool-result.db'}")
    execution_id = "verified-result"
    agent_id = "worker"
    task = "Verify the saved tool result."
    arguments = {"query": "verified"}
    _saved_tool_call_transcript(
        repository, execution_id, agent_id, task, "lookup", arguments
    )
    prepared = repository.prepare_tool_invocation(
        execution_id,
        agent_id,
        0,
        "lookup",
        arguments_fingerprint(arguments),
        idempotency_key=invocation_idempotency_key(execution_id, agent_id, 0),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])
    repository.complete_tool_invocation(
        prepared["invocation_id"], {"result": "verified"}
    )
    repository.append_agent_transcript_message(
        execution_id,
        agent_id,
        0,
        2,
        {
            "role": "tool",
            "tool_call_id": "crash-call-1",
            "content": json.dumps({"result": "verified"}),
        },
    )

    class Provider:
        async def complete(self, *, messages, **kwargs):
            assert messages[-1]["role"] == "tool"
            return ProviderResponse(content="Transcript verified.")

    handler_calls = []
    registry = ToolRegistry()
    registry.register(
        Tool("lookup", "Lookup.", lambda query: handler_calls.append(query))
    )
    permissions = ToolPermissions(frozenset({"lookup"}))
    runner = LLMRunner(
        Provider(),
        "test-model",
        tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions),
        permissions=permissions,
    )
    context = AgentContext(task)
    context.state.update({
        "tool_invocation_repository": repository,
        "execution_id": execution_id,
        "_agent_attempt": 0,
        "resume_tool_transcript": True,
    })

    result = await runner.run(
        Agent(agent_id, "Worker", "Verify.", tools=("lookup",)),
        context,
    )

    assert result.output == "Transcript verified."
    assert handler_calls == []
    repository.engine.dispose()


def test_tool_resume_preflight_rejects_uncertain_non_idempotent_invocation(tmp_path):
    from engine.agents.llm_runner import ToolTranscriptRecoveryError
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import arguments_fingerprint, invocation_idempotency_key, tool_contract_fingerprint

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'preflight-non-idempotent.db'}")
    _saved_tool_call_transcript(
        repository, "preflight-non-idempotent", "worker", "Perform safely.",
        "perform", {"value": "unknown"},
    )
    perform_tool = Tool("perform", "Perform work.", lambda value: value)
    prepared = repository.prepare_tool_invocation(
        "preflight-non-idempotent",
        "worker",
        0,
        "perform",
        arguments_fingerprint({"value": "unknown"}),
        tool_contract_fingerprint=tool_contract_fingerprint(perform_tool),
        idempotency_key=invocation_idempotency_key(
            "preflight-non-idempotent", "worker", 0
        ),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])

    class Provider:
        async def complete(self, **kwargs):
            raise AssertionError("Preflight must not call the model.")

    registry = ToolRegistry()
    registry.register(perform_tool)
    permissions = ToolPermissions(frozenset({"perform"}))
    runner = LLMRunner(
        Provider(), "test-model", tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions), permissions=permissions,
    )

    with pytest.raises(ToolTranscriptRecoveryError, match="uncertain non-idempotent"):
        runner.validate_tool_resume(
            "preflight-non-idempotent",
            Agent("worker", "Worker", "Perform.", tools=("perform",)),
            repository,
        )
    repository.engine.dispose()


def test_tool_resume_preflight_allows_uncertain_idempotent_invocation_within_ttl(tmp_path):
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry
    from engine.tools.executor import arguments_fingerprint, invocation_idempotency_key, tool_contract_fingerprint

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'preflight-idempotent.db'}")
    execution_id = "preflight-idempotent"
    arguments = {"document_id": "doc-9"}
    _saved_tool_call_transcript(
        repository, execution_id, "publisher", "Publish safely.",
        "publish", arguments,
    )
    publish_tool = Tool(
        "publish", "Publish.", lambda document_id, request_key: document_id,
        supports_idempotency=True,
        idempotency_key_parameter="request_key",
        idempotency_retention_seconds=3600,
    )
    prepared = repository.prepare_tool_invocation(
        execution_id,
        "publisher",
        0,
        "publish",
        arguments_fingerprint(arguments),
        tool_contract_fingerprint=tool_contract_fingerprint(publish_tool),
        idempotency_key=invocation_idempotency_key(execution_id, "publisher", 0),
    )
    repository.mark_tool_invocation_running(prepared["invocation_id"])

    class Provider:
        async def complete(self, **kwargs):
            raise AssertionError("Preflight must not call the model.")

    registry = ToolRegistry()
    registry.register(publish_tool)
    permissions = ToolPermissions(frozenset({"publish"}))
    runner = LLMRunner(
        Provider(), "test-model", tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions), permissions=permissions,
    )

    assert runner.validate_tool_resume(
        execution_id,
        Agent("publisher", "Publisher", "Publish.", tools=("publish",)),
        repository,
    ) is True
    repository.engine.dispose()


def test_tool_resume_preflight_rejects_multiple_agent_attempts(tmp_path):
    from engine.agents.llm_runner import ToolTranscriptRecoveryError
    from engine.persistence import WorkflowRepository
    from engine.tools import Tool, ToolExecutor, ToolPermissions, ToolRegistry

    repository = WorkflowRepository(f"sqlite:///{tmp_path / 'preflight-attempts.db'}")
    repository.append_agent_transcript_message(
        "attempt-run", "worker", 0, 0,
        {"role": "user", "content": "First attempt."},
    )
    repository.append_agent_transcript_message(
        "attempt-run", "worker", 1, 0,
        {"role": "user", "content": "Second attempt."},
    )

    class Provider:
        async def complete(self, **kwargs):
            raise AssertionError("Preflight must not call the model.")

    registry = ToolRegistry()
    registry.register(Tool("perform", "Perform.", lambda: "done"))
    permissions = ToolPermissions(frozenset({"perform"}))
    runner = LLMRunner(
        Provider(), "test-model", tool_registry=registry,
        tool_executor=ToolExecutor(registry, permissions), permissions=permissions,
    )

    with pytest.raises(ToolTranscriptRecoveryError, match="multiple or non-zero"):
        runner.validate_tool_resume(
            "attempt-run",
            Agent("worker", "Worker", "Perform.", tools=("perform",)),
            repository,
        )
    repository.engine.dispose()
