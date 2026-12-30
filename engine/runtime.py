"""Environment-based construction of the default model-backed agent runtime."""

from collections.abc import Mapping
import os

from engine.agents.llm_runner import LLMRunner
from engine.providers.openai_compatible import OpenAICompatibleProvider
from engine.persistence import WorkflowRepository
from engine.workflows.service import WorkflowExecutionService

DEFAULT_BASE_URL = "https://api.openai.com/v1"


def create_default_workflow_service(
    environ: Mapping[str, str] | None = None,
) -> WorkflowExecutionService | None:
    """Build the default runtime when model configuration is present.

    Set AGENT_PLATFORM_MODEL and either AGENT_PLATFORM_API_KEY (hosted
    provider) or AGENT_PLATFORM_BASE_URL (for a local OpenAI-compatible server).
    The API key is optional for local servers.
    """
    env = os.environ if environ is None else environ
    model = env.get("AGENT_PLATFORM_MODEL", "").strip()
    api_key = env.get("AGENT_PLATFORM_API_KEY", "").strip() or None
    base_url = env.get("AGENT_PLATFORM_BASE_URL", DEFAULT_BASE_URL).strip().rstrip("/")

    if not model:
        return None
    if not base_url:
        raise ValueError("AGENT_PLATFORM_BASE_URL must not be empty.")
    if base_url == DEFAULT_BASE_URL and not api_key:
        raise ValueError(
            "AGENT_PLATFORM_API_KEY is required when using the default OpenAI endpoint."
        )

    timeout_text = env.get("AGENT_PLATFORM_MODEL_TIMEOUT", "60")
    try:
        timeout = float(timeout_text)
    except ValueError as exc:
        raise ValueError("AGENT_PLATFORM_MODEL_TIMEOUT must be a number.") from exc
    if timeout <= 0:
        raise ValueError("AGENT_PLATFORM_MODEL_TIMEOUT must be greater than zero.")

    concurrency_text = env.get("AGENT_PLATFORM_MAX_CONCURRENT_AGENTS", "50")
    try:
        max_concurrent_agents = int(concurrency_text)
    except ValueError as exc:
        raise ValueError("AGENT_PLATFORM_MAX_CONCURRENT_AGENTS must be an integer.") from exc
    if max_concurrent_agents < 1:
        raise ValueError("AGENT_PLATFORM_MAX_CONCURRENT_AGENTS must be greater than zero.")

    provider = OpenAICompatibleProvider(
        base_url=base_url,
        api_key=api_key,
        timeout=timeout,
    )
    runner = LLMRunner(provider=provider, default_model=model)
    repository = WorkflowRepository(env.get("AGENT_PLATFORM_DATABASE_URL"))
    return WorkflowExecutionService(
        runner, repository, max_concurrent_agents=max_concurrent_agents
    )
