import json
from typing import Any

from engine.agents.base import Agent, AgentContext, AgentResult
from engine.providers.base import ModelProvider
from engine.tools.executor import ToolExecutor
from engine.tools.permissions import ToolPermissions
from engine.tools.registry import ToolRegistry
from engine.tools.types import ToolCall


class LLMRunner:
    def __init__(
        self,
        provider: ModelProvider,
        default_model: str,
        *,
        tool_registry: ToolRegistry | None = None,
        tool_executor: ToolExecutor | None = None,
        permissions: ToolPermissions | None = None,
        max_tool_rounds: int = 5,
    ):
        if not default_model.strip():
            raise ValueError("default_model must not be empty")
        if max_tool_rounds < 1:
            raise ValueError("max_tool_rounds must be at least 1")
        if tool_executor is not None and tool_registry is None:
            raise ValueError("tool_registry is required when tool_executor is configured")
        self.provider = provider
        self.default_model = default_model
        self.tool_registry = tool_registry
        self.tool_executor = tool_executor
        self.permissions = permissions
        self.max_tool_rounds = max_tool_rounds

    @staticmethod
    def _persist_transcript_message(
        context: AgentContext,
        agent_id: str,
        sequence: int,
        message: dict[str, Any],
    ) -> None:
        repository = context.state.get("tool_invocation_repository")
        execution_id = context.state.get("execution_id")
        if repository is None or not execution_id:
            return
        repository.append_agent_transcript_message(
            execution_id,
            agent_id,
            context.state.get("_agent_attempt", 0),
            sequence,
            message,
        )

    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        model = agent.model or self.default_model
        messages: list[dict[str, Any]] = [{
            "role": "user",
            "content": (
                f"Task:\n{context.task}\n\n"
                f"Previous workflow output:\n"
                f"{context.state.get('previous_output', 'No previous output.')}\n\n"
                f"All completed agent outputs (JSON):\n"
                f"{json.dumps(context.state.get('agent_outputs', {}), ensure_ascii=False, default=str)}"
            ),
        }]

        available = self._available_tools(agent)
        if agent.tools and not available:
            raise PermissionError(f"Agent {agent.id!r} has no permitted registered tools.")
        if not available:
            if hasattr(self.provider, "complete"):
                response = await self.provider.complete(
                    model=model,
                    system_prompt=agent.instructions,
                    messages=messages,
                )
                if response.content is None:
                    raise RuntimeError("Provider returned no text response.")
                return AgentResult(
                    agent_id=agent.id,
                    output=response.content,
                    usage=self._usage_dict(getattr(response, "usage", None)),
                )
            output = await self.provider.generate(
                model=model,
                system_prompt=agent.instructions,
                messages=messages,
            )
            return AgentResult(agent_id=agent.id, output=output)

        if not hasattr(self.provider, "complete"):
            raise RuntimeError("The configured model provider does not support tool calling.")

        schemas = [self._tool_schema(tool) for tool in available]
        usage_totals: dict[str, int] = {}
        # The transcript is append-only within an agent attempt. The tool-call
        # response is stored before any corresponding handler can run.
        transcript_sequence = 0
        self._persist_transcript_message(
            context, agent.id, transcript_sequence, messages[0]
        )
        transcript_sequence += 1
        # Reset for each agent attempt so a retry reuses the same durable call
        # positions. A changed tool or argument at a position is rejected by the ledger.
        call_index = 0
        for _ in range(self.max_tool_rounds + 1):
            response = await self.provider.complete(
                model=model,
                system_prompt=agent.instructions,
                messages=messages,
                tools=schemas,
            )
            self._accumulate_usage(usage_totals, getattr(response, "usage", None))
            if not response.tool_calls:
                if response.content is None:
                    raise RuntimeError("Provider returned neither text nor tool calls.")
                final_message = {"role": "assistant", "content": response.content}
                self._persist_transcript_message(
                    context, agent.id, transcript_sequence, final_message
                )
                return AgentResult(
                    agent_id=agent.id,
                    output=response.content,
                    usage=self._finalize_usage(usage_totals),
                )

            assistant_message: dict[str, Any] = {
                "role": "assistant",
                "content": response.content,
                "tool_calls": [{
                    "id": call.id,
                    "type": "function",
                    "function": {
                        "name": call.name,
                        "arguments": json.dumps(call.arguments),
                    },
                } for call in response.tool_calls],
            }
            messages.append(assistant_message)
            self._persist_transcript_message(
                context, agent.id, transcript_sequence, assistant_message
            )
            transcript_sequence += 1

            for call in response.tool_calls:
                if call.name not in {tool.name for tool in available}:
                    raise PermissionError(
                        f"Agent {agent.id!r} requested unavailable tool {call.name!r}."
                    )
                result = await self.tool_executor.execute(
                    agent_id=agent.id,
                    call=ToolCall(tool_name=call.name, arguments=call.arguments),
                    approval_handler=context.state.get("approval_handler"),
                    invocation_repository=context.state.get(
                        "tool_invocation_repository"
                    ),
                    execution_id=context.state.get("execution_id"),
                    call_index=call_index,
                )
                call_index += 1
                tool_message = {
                    "role": "tool",
                    "tool_call_id": call.id,
                    "content": json.dumps(result.output, default=str),
                }
                messages.append(tool_message)
                self._persist_transcript_message(
                    context, agent.id, transcript_sequence, tool_message
                )
                transcript_sequence += 1

        raise RuntimeError(
            f"Agent {agent.id!r} exceeded the maximum of {self.max_tool_rounds} tool rounds."
        )

    @staticmethod
    def _usage_dict(usage) -> dict[str, int] | None:
        if usage is None:
            return None
        values = {
            key: getattr(usage, key, None)
            for key in ("prompt_tokens", "completion_tokens", "total_tokens")
        }
        clean = {
            key: value for key, value in values.items()
            if isinstance(value, int) and not isinstance(value, bool) and value >= 0
        }
        if "total_tokens" not in clean and {
            "prompt_tokens", "completion_tokens"
        }.issubset(clean):
            clean["total_tokens"] = clean["prompt_tokens"] + clean["completion_tokens"]
        return clean or None

    @classmethod
    def _accumulate_usage(cls, totals: dict[str, int], usage) -> None:
        values = cls._usage_dict(usage)
        if values is None:
            return
        for key, value in values.items():
            totals[key] = totals.get(key, 0) + value

    @staticmethod
    def _finalize_usage(totals: dict[str, int]) -> dict[str, int] | None:
        return totals or None

    def _available_tools(self, agent: Agent):
        if not agent.tools:
            return []
        if self.tool_registry is None or self.tool_executor is None or self.permissions is None:
            raise RuntimeError("Agent tools require a registry, executor, and permissions.")
        tools = []
        for name in agent.tools:
            if not self.permissions.allows(name):
                continue
            try:
                tools.append(self.tool_registry.get(name))
            except KeyError:
                continue
        return tools

    @staticmethod
    def _tool_schema(tool):
        return {
            "type": "function",
            "function": {
                "name": tool.name,
                "description": tool.description,
                "parameters": tool.parameters,
            },
        }
