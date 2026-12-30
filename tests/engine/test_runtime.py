import json

import httpx
import pytest

TEST_API_KEY = "runtime-test-api-key-longer-than-32-characters"
TEST_API_KEYS = {TEST_API_KEY: {"subject": "runtime-user", "roles": ["user"]}}

from engine.agents import Agent, AgentContext
from engine.providers import OpenAICompatibleProvider
from engine.runtime import create_default_workflow_service


def test_runtime_is_disabled_without_model_configuration():
    assert create_default_workflow_service({}) is None


def test_runtime_requires_key_for_default_openai_endpoint():
    with pytest.raises(ValueError, match="API_KEY is required"):
        create_default_workflow_service({"AGENT_PLATFORM_MODEL": "gpt-test"})


def test_runtime_can_configure_local_openai_compatible_server():
    service = create_default_workflow_service({
        "AGENT_PLATFORM_MODEL": "qwen2.5:7b",
        "AGENT_PLATFORM_BASE_URL": "http://localhost:11434/v1",
        "AGENT_PLATFORM_DATABASE_URL": "sqlite:///:memory:",
    })
    assert service is not None
    assert service.runner.default_model == "qwen2.5:7b"
    assert service.runner.provider.base_url == "http://localhost:11434/v1"
    assert service.runner.provider.api_key is None


def test_runtime_rejects_invalid_timeout():
    with pytest.raises(ValueError, match="must be a number"):
        create_default_workflow_service({
            "AGENT_PLATFORM_MODEL": "local-model",
            "AGENT_PLATFORM_BASE_URL": "http://localhost:1234/v1",
            "AGENT_PLATFORM_MODEL_TIMEOUT": "fast",
        })


@pytest.mark.asyncio
async def test_llm_runner_calls_openai_compatible_endpoint():
    requests = []

    async def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={
            "choices": [{"message": {"role": "assistant", "content": "Research complete."}}]
        })

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    provider = OpenAICompatibleProvider(
        base_url="http://model.test/v1",
        api_key="test-key",
        client=client,
    )
    service = create_default_workflow_service({
        "AGENT_PLATFORM_MODEL": "test-model",
        "AGENT_PLATFORM_BASE_URL": "http://model.test/v1",
        "AGENT_PLATFORM_API_KEY": "test-key",
        "AGENT_PLATFORM_DATABASE_URL": "sqlite:///:memory:",
    })
    assert service is not None
    service.runner.provider = provider

    result = await service.runner.run(
        Agent("researcher", "Researcher", "Find reliable facts."),
        AgentContext(task="Research agent orchestration"),
    )
    await client.aclose()

    assert result.output == "Research complete."
    assert len(requests) == 1
    assert requests[0].url.path == "/v1/chat/completions"
    assert requests[0].headers["authorization"] == "Bearer test-key"
    body = json.loads(requests[0].content)
    assert body["model"] == "test-model"
    assert body["messages"][0] == {"role": "system", "content": "Find reliable facts."}


@pytest.mark.asyncio
async def test_api_event_stream_uses_sse_frame_delimiters():
    from httpx import ASGITransport, AsyncClient
    from engine.agents import AgentResult
    from engine.workflows import WorkflowDefinition, WorkflowExecutionService
    from services.api.app import create_app

    class ImmediateRunner:
        async def run(self, agent, context):
            return AgentResult(agent.id, "done")

    service = WorkflowExecutionService(ImmediateRunner())
    execution_id = await service.start(
        WorkflowDefinition("SSE", (Agent("writer", "Writer", "Write"),)),
        "Write a short note",
        owner_id="runtime-user",
    )
    async with AsyncClient(
        transport=ASGITransport(app=create_app(service, api_keys=TEST_API_KEYS)), base_url="http://test", headers={"Authorization": f"Bearer {TEST_API_KEY}"}
    ) as client:
        response = await client.get(f"/workflows/runs/{execution_id}/events")

    assert response.status_code == 200
    assert "\\n\\n" not in response.text
    assert response.text.count("\n\n") >= 1



def test_runtime_configures_global_agent_concurrency_limit():
    service = create_default_workflow_service({
        "AGENT_PLATFORM_MODEL": "local-model",
        "AGENT_PLATFORM_BASE_URL": "http://localhost:1234/v1",
        "AGENT_PLATFORM_MAX_CONCURRENT_AGENTS": "7",
        "AGENT_PLATFORM_DATABASE_URL": "sqlite:///:memory:",
    })
    assert service is not None
    assert service.max_concurrent_agents == 7


@pytest.mark.parametrize("value", ["zero", "0", "-2"])
def test_runtime_rejects_invalid_global_agent_concurrency_limit(value):
    with pytest.raises(ValueError, match="AGENT_PLATFORM_MAX_CONCURRENT_AGENTS"):
        create_default_workflow_service({
            "AGENT_PLATFORM_MODEL": "local-model",
            "AGENT_PLATFORM_BASE_URL": "http://localhost:1234/v1",
            "AGENT_PLATFORM_MAX_CONCURRENT_AGENTS": value,
        })
