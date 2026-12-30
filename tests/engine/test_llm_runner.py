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
            json={"choices": [{"message": {"content": "Research complete."}}]},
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
                return ProviderResponse(tool_calls=(ProviderToolCall(
                    id="call-1", name="lookup", arguments={"query": "weather"}
                ),))
            return ProviderResponse(content="The tool returned sunny.")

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
