import inspect

from engine.tools.types import Tool


class ToolRegistry:
    def __init__(self):
        self._tools: dict[str, Tool] = {}

    def register(self, tool: Tool) -> None:
        if not tool.name.strip():
            raise ValueError("Tool name must not be empty.")
        if not isinstance(tool.contract_version, str) or not tool.contract_version.strip():
            raise ValueError("Tool contract_version must be a non-empty string.")
        if tool.name in self._tools:
            raise ValueError(f"Tool {tool.name!r} is already registered.")
        if not isinstance(tool.supports_idempotency, bool):
            raise ValueError("supports_idempotency must be a boolean.")
        if tool.supports_idempotency:
            parameter = tool.idempotency_key_parameter
            if not isinstance(parameter, str) or not parameter.strip():
                raise ValueError(
                    "Idempotent tools must declare a non-empty idempotency_key_parameter."
                )
            retention = tool.idempotency_retention_seconds
            if (
                isinstance(retention, bool)
                or not isinstance(retention, int)
                or retention < 1
            ):
                raise ValueError(
                    "Idempotent tools must declare a positive idempotency_retention_seconds."
                )
            try:
                signature = inspect.signature(tool.handler)
            except (TypeError, ValueError) as exc:
                raise ValueError(
                    "Cannot validate the idempotency-key parameter for this tool handler."
                ) from exc
            declared = signature.parameters.get(parameter)
            accepts_keywords = any(
                item.kind == inspect.Parameter.VAR_KEYWORD
                for item in signature.parameters.values()
            )
            if declared is None and not accepts_keywords:
                raise ValueError(
                    f"Tool handler must accept the idempotency-key parameter {parameter!r}."
                )
            if declared is not None and declared.kind not in (
                inspect.Parameter.POSITIONAL_OR_KEYWORD,
                inspect.Parameter.KEYWORD_ONLY,
            ):
                raise ValueError(
                    f"Idempotency-key parameter {parameter!r} must accept a keyword value."
                )
        elif (
            tool.idempotency_key_parameter is not None
            or tool.idempotency_retention_seconds is not None
        ):
            raise ValueError(
                "Tool idempotency metadata requires supports_idempotency=True."
            )
        self._tools[tool.name] = tool

    def get(self, name: str) -> Tool:
        try:
            return self._tools[name]
        except KeyError as exc:
            raise KeyError(f"Tool {name!r} is not registered.") from exc

    def list(self) -> list[Tool]:
        return list(self._tools.values())
