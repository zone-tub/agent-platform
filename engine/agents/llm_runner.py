import json
from datetime import datetime, timezone
from typing import Any

from engine.agents.base import Agent, AgentContext, AgentResult
from engine.providers.base import ModelProvider
from engine.tools.executor import (
    ToolApprovalDenied,
    ToolExecutor,
    ToolInvocationRecoveryError,
    tool_contract_fingerprint,
)
from engine.tools.permissions import ToolPermissions
from engine.tools.registry import ToolRegistry
from engine.tools.types import ToolCall


class ToolTranscriptRecoveryError(RuntimeError):
    """Raised when a saved tool transcript cannot be resumed safely."""


class LLMRunner:
    supports_tool_transcript_replay = True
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

    def validate_tool_resume(self, execution_id: str, agent: Agent, repository) -> bool:
        """Validate persisted tool state before a workflow is queued for resume.

        Returns True when this agent has a transcript that must be replayed.
        A tool agent with no transcript and no invocation records has not issued
        a durable tool call and can safely start normally.
        """
        if not hasattr(self.provider, "complete"):
            raise ToolTranscriptRecoveryError(
                "The configured model provider does not support tool-calling recovery."
            )
        try:
            available = self._available_tools(agent)
        except Exception as exc:
            raise ToolTranscriptRecoveryError(
                f"Agent {agent.id!r} no longer has its required tool configuration."
            ) from exc
        available_by_name = {tool.name: tool for tool in available}
        if set(available_by_name) != set(agent.tools):
            raise ToolTranscriptRecoveryError(
                f"Agent {agent.id!r} has unavailable or unpermitted tools."
            )

        attempts = repository.list_agent_transcript_attempts(execution_id, agent.id)
        invocations = repository.list_tool_invocations(execution_id, agent.id)
        if not attempts:
            if invocations:
                raise ToolTranscriptRecoveryError(
                    f"Agent {agent.id!r} has tool invocations but no saved model transcript."
                )
            return False
        # Invocation positions currently identify an agent call sequence, not a
        # retry attempt. Until the ledger is attempt-scoped, only one attempt is safe.
        if attempts != (0,):
            raise ToolTranscriptRecoveryError(
                f"Agent {agent.id!r} has multiple or non-zero transcript attempts; "
                "automatic recovery is not safe."
            )

        records = repository.list_agent_transcript(execution_id, agent.id, 0)
        if not records or [item["sequence"] for item in records] != list(range(len(records))):
            raise ToolTranscriptRecoveryError(
                f"Agent {agent.id!r} has an incomplete or non-contiguous transcript."
            )
        if records[0]["message"].get("role") != "user":
            raise ToolTranscriptRecoveryError(
                f"Agent {agent.id!r} transcript does not start with its user message."
            )

        cursor = 1
        call_index = 0
        while cursor < len(records):
            message = records[cursor]["message"]
            if message.get("role") == "tool":
                raise ToolTranscriptRecoveryError(
                    "Saved transcript contains an unpaired tool result."
                )
            if message.get("role") != "assistant" or not message.get("tool_calls"):
                cursor += 1
                continue

            cursor += 1
            for saved_call in message["tool_calls"]:
                function = saved_call.get("function", {})
                tool_name = function.get("name")
                tool = available_by_name.get(tool_name)
                if tool is None:
                    raise ToolTranscriptRecoveryError(
                        f"Saved transcript requests unavailable tool {tool_name!r}."
                    )
                raw_arguments = function.get("arguments", "{}")
                try:
                    arguments = (
                        json.loads(raw_arguments)
                        if isinstance(raw_arguments, str)
                        else raw_arguments
                    )
                except (TypeError, ValueError) as exc:
                    raise ToolTranscriptRecoveryError(
                        "Saved transcript contains invalid tool-call arguments."
                    ) from exc
                if not isinstance(arguments, dict):
                    raise ToolTranscriptRecoveryError(
                        "Saved transcript tool-call arguments must be a JSON object."
                    )

                result_message = None
                if cursor < len(records):
                    candidate = records[cursor]["message"]
                    if candidate.get("role") == "tool":
                        if candidate.get("tool_call_id") != saved_call.get("id"):
                            raise ToolTranscriptRecoveryError(
                                "Saved transcript tool results are out of order."
                            )
                        result_message = candidate
                        cursor += 1
                    elif cursor < len(records):
                        raise ToolTranscriptRecoveryError(
                            "Saved transcript is missing a tool result before the next message."
                        )

                invocation = repository.get_tool_invocation_at_position(
                    execution_id, agent.id, call_index
                )
                if invocation is None:
                    if result_message is not None:
                        raise ToolTranscriptRecoveryError(
                            "Saved transcript contains a tool result without a durable invocation."
                        )
                else:
                    fingerprint = self._arguments_fingerprint(arguments)
                    if (
                        invocation["tool_name"] != tool_name
                        or invocation["arguments_fingerprint"] != fingerprint
                    ):
                        raise ToolTranscriptRecoveryError(
                            "Saved tool call does not match its durable invocation identity."
                        )
                    saved_contract = invocation.get("tool_contract_fingerprint")
                    if saved_contract is None and invocation["status"] != "succeeded":
                        raise ToolTranscriptRecoveryError(
                            "Legacy tool invocation has no contract fingerprint and cannot be replayed safely."
                        )
                    if saved_contract is not None and saved_contract != tool_contract_fingerprint(tool):
                        raise ToolTranscriptRecoveryError(
                            "Registered tool contract differs from the contract used for the saved invocation."
                        )
                    if tool.requires_approval:
                        approval_id = invocation.get("approval_id")
                        approval = repository.get_approval(approval_id) if approval_id else None
                        if approval is None or (
                            approval["status"] != "approved"
                            or approval["execution_id"] != execution_id
                            or approval["agent_id"] != agent.id
                            or approval["call_index"] != call_index
                            or approval["tool_name"] != tool_name
                            or approval["arguments_fingerprint"] != fingerprint
                        ):
                            raise ToolTranscriptRecoveryError(
                                "Saved tool invocation has no matching approved authorization."
                            )

                    status = invocation["status"]
                    if status == "succeeded":
                        if result_message is not None and result_message.get("content") != json.dumps(
                            invocation["output"], default=str
                        ):
                            raise ToolTranscriptRecoveryError(
                                "Saved tool result differs from the durable invocation output."
                            )
                    elif status == "prepared":
                        if result_message is not None:
                            raise ToolTranscriptRecoveryError(
                                "A prepared invocation cannot have a saved tool result."
                            )
                    elif status in ("running", "failed"):
                        if result_message is not None:
                            raise ToolTranscriptRecoveryError(
                                "An uncertain invocation cannot have a saved tool result."
                            )
                        if (
                            not tool.supports_idempotency
                            or not invocation.get("idempotency_key")
                        ):
                            raise ToolTranscriptRecoveryError(
                                "An uncertain non-idempotent invocation cannot be resumed safely."
                            )
                        age_seconds = (
                            datetime.now(timezone.utc) - invocation["created_at"]
                        ).total_seconds()
                        if age_seconds >= tool.idempotency_retention_seconds:
                            raise ToolTranscriptRecoveryError(
                                "The tool invocation is outside its idempotency retention window."
                            )
                    else:
                        raise ToolTranscriptRecoveryError(
                            f"Unknown tool invocation status {status!r}."
                        )
                call_index += 1

        invocation_indexes = [item["call_index"] for item in invocations]
        if (
            len(invocations) > call_index
            or invocation_indexes != list(range(len(invocations)))
        ):
            raise ToolTranscriptRecoveryError(
                "Tool invocation ledger contains records outside the saved call sequence."
            )
        return True

    @staticmethod
    def _arguments_fingerprint(arguments: dict[str, Any]) -> str:
        from engine.tools.executor import arguments_fingerprint
        return arguments_fingerprint(arguments)

    async def _restore_tool_transcript(
        self,
        agent: Agent,
        context: AgentContext,
        initial_message: dict[str, Any],
        available: list,
    ) -> tuple[list[dict[str, Any]], int, int, str | None]:
        repository = context.state.get("tool_invocation_repository")
        execution_id = context.state.get("execution_id")
        if repository is None or not execution_id:
            raise ToolTranscriptRecoveryError(
                "Transcript replay requires durable invocation persistence and an execution ID."
            )
        attempt_index = context.state.get(
            "resume_agent_attempt", context.state.get("_agent_attempt", 0)
        )
        records = repository.list_agent_transcript(
            execution_id, agent.id, attempt_index
        )
        if not records:
            raise ToolTranscriptRecoveryError(
                f"No saved transcript exists for agent {agent.id!r} attempt {attempt_index}."
            )
        if [item["sequence"] for item in records] != list(range(len(records))):
            raise ToolTranscriptRecoveryError("Saved tool transcript has a sequence gap.")
        if records[0]["message"] != initial_message:
            raise ToolTranscriptRecoveryError(
                "Saved tool transcript does not match the current agent input; refusing replay."
            )

        messages: list[dict[str, Any]] = []
        call_index = 0
        cursor = 0
        available_names = {tool.name for tool in available}
        while cursor < len(records):
            message = records[cursor]["message"]
            if message.get("role") == "assistant" and message.get("tool_calls"):
                messages.append(message)
                cursor += 1
                for saved_call in message["tool_calls"]:
                    function = saved_call.get("function", {})
                    tool_name = function.get("name")
                    if not isinstance(tool_name, str) or tool_name not in available_names:
                        raise ToolTranscriptRecoveryError(
                            f"Saved transcript requests unavailable tool {tool_name!r}."
                        )
                    raw_arguments = function.get("arguments", "{}")
                    try:
                        arguments = (
                            json.loads(raw_arguments)
                            if isinstance(raw_arguments, str)
                            else raw_arguments
                        )
                    except (TypeError, ValueError) as exc:
                        raise ToolTranscriptRecoveryError(
                            "Saved transcript contains invalid tool-call arguments."
                        ) from exc
                    if not isinstance(arguments, dict):
                        raise ToolTranscriptRecoveryError(
                            "Saved transcript tool-call arguments must be a JSON object."
                        )

                    if cursor < len(records):
                        next_message = records[cursor]["message"]
                        if (
                            next_message.get("role") != "tool"
                            or next_message.get("tool_call_id") != saved_call.get("id")
                        ):
                            raise ToolTranscriptRecoveryError(
                                "Saved transcript tool results are out of order; refusing replay."
                            )
                        invocation = repository.get_tool_invocation_at_position(
                            execution_id, agent.id, call_index
                        )
                        if invocation is None:
                            raise ToolTranscriptRecoveryError(
                                "Saved transcript contains a tool result without a durable invocation."
                            )
                        tool = next(item for item in available if item.name == tool_name)
                        saved_contract = invocation.get("tool_contract_fingerprint")
                        if (
                            invocation["tool_name"] != tool_name
                            or invocation["arguments_fingerprint"]
                            != self._arguments_fingerprint(arguments)
                            or invocation["status"] != "succeeded"
                            or (
                                saved_contract is not None
                                and saved_contract != tool_contract_fingerprint(tool)
                            )
                        ):
                            raise ToolTranscriptRecoveryError(
                                "Saved tool result does not match a succeeded durable invocation."
                            )
                        if tool.requires_approval:
                            approval = repository.get_approval(
                                invocation.get("approval_id")
                            ) if invocation.get("approval_id") else None
                            if approval is None or (
                                approval["status"] != "approved"
                                or approval["execution_id"] != execution_id
                                or approval["agent_id"] != agent.id
                                or approval["call_index"] != call_index
                                or approval["tool_name"] != tool_name
                                or approval["arguments_fingerprint"]
                                != invocation["arguments_fingerprint"]
                            ):
                                raise ToolTranscriptRecoveryError(
                                    "Saved tool result has no matching approved authorization."
                                )
                        expected_content = json.dumps(invocation["output"], default=str)
                        if next_message.get("content") != expected_content:
                            raise ToolTranscriptRecoveryError(
                                "Saved tool result content differs from the durable invocation output."
                            )
                        messages.append(next_message)
                        cursor += 1
                    else:
                        try:
                            result = await self.tool_executor.execute(
                                agent_id=agent.id,
                                call=ToolCall(tool_name=tool_name, arguments=arguments),
                                approval_handler=context.state.get("approval_handler"),
                                invocation_repository=repository,
                                execution_id=execution_id,
                                call_index=call_index,
                                lease_worker_id=context.state.get("execution_lease_worker_id"),
                            )
                        except (ToolInvocationRecoveryError, ToolApprovalDenied, ValueError) as exc:
                            raise ToolTranscriptRecoveryError(
                                f"Saved tool call at position {call_index} cannot be reconciled safely: {exc}"
                            ) from exc
                        tool_message = {
                            "role": "tool",
                            "tool_call_id": saved_call.get("id"),
                            "content": json.dumps(result.output, default=str),
                        }
                        repository.append_agent_transcript_message(
                            execution_id,
                            agent.id,
                            attempt_index,
                            cursor,
                            tool_message,
                        )
                        messages.append(tool_message)
                        cursor += 1
                    call_index += 1
                continue

            if message.get("role") == "tool":
                raise ToolTranscriptRecoveryError(
                    "Saved transcript contains an unpaired tool result; refusing replay."
                )
            messages.append(message)
            cursor += 1

        final_output = None
        if messages and messages[-1].get("role") == "assistant":
            final_output = messages[-1].get("content")
        return messages, call_index, cursor, final_output

    async def run(self, agent: Agent, context: AgentContext) -> AgentResult:
        model = agent.model or self.default_model
        initial_message: dict[str, Any] = {
            "role": "user",
            "content": (
                f"Task:\n{context.task}\n\n"
                f"Previous workflow output:\n"
                f"{context.state.get('previous_output', 'No previous output.')}\n\n"
                f"All completed agent outputs (JSON):\n"
                f"{json.dumps(context.state.get('agent_outputs', {}), ensure_ascii=False, default=str)}"
            ),
        }
        messages: list[dict[str, Any]] = [initial_message]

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
        if context.state.get("resume_tool_transcript"):
            messages, call_index, transcript_sequence, saved_output = (
                await self._restore_tool_transcript(
                    agent, context, initial_message, available
                )
            )
            if saved_output is not None:
                return AgentResult(
                    agent_id=agent.id,
                    output=saved_output,
                    usage=None,
                )
        else:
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
                    lease_worker_id=context.state.get("execution_lease_worker_id"),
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
