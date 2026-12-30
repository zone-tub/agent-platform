import json
from typing import Any

import httpx

from engine.providers.base import ProviderResponse, ProviderToolCall, ProviderUsage


class ProviderError(Exception):
    pass


class OpenAICompatibleProvider:
    def __init__(
        self,
        base_url: str = "https://api.openai.com/v1",
        api_key: str | None = None,
        timeout: float = 60.0,
        client: httpx.AsyncClient | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        self.timeout = timeout
        self._client = client

    async def complete(
        self,
        *,
        model: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]] | None = None,
        **options: Any,
    ) -> ProviderResponse:
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"

        payload = {
            "model": model,
            "messages": [{"role": "system", "content": system_prompt}, *messages],
            **options,
        }
        if tools:
            payload["tools"] = tools
            payload.setdefault("tool_choice", "auto")

        try:
            if self._client is not None:
                response = await self._client.post(
                    f"{self.base_url}/chat/completions",
                    headers=headers,
                    json=payload,
                    timeout=self.timeout,
                )
            else:
                async with httpx.AsyncClient(timeout=self.timeout) as client:
                    response = await client.post(
                        f"{self.base_url}/chat/completions",
                        headers=headers,
                        json=payload,
                    )
            response.raise_for_status()
            data = response.json()
        except httpx.HTTPStatusError as exc:
            detail = exc.response.text[:1000]
            raise ProviderError(
                f"Model provider returned HTTP {exc.response.status_code}: {detail}"
            ) from exc
        except (httpx.HTTPError, ValueError) as exc:
            raise ProviderError(f"Model provider request failed: {exc}") from exc

        try:
            message = data["choices"][0]["message"]
            content = message.get("content")
            raw_calls = message.get("tool_calls") or []
        except (KeyError, IndexError, TypeError, AttributeError) as exc:
            raise ProviderError("Model provider returned an unexpected response.") from exc

        calls = []
        usage = self._parse_usage(data.get("usage"))
        try:
            for raw_call in raw_calls:
                function = raw_call["function"]
                arguments = function.get("arguments", "{}")
                if isinstance(arguments, str):
                    arguments = json.loads(arguments)
                if not isinstance(arguments, dict):
                    raise ValueError("Tool arguments must be a JSON object.")
                calls.append(ProviderToolCall(
                    id=raw_call["id"],
                    name=function["name"],
                    arguments=arguments,
                ))
        except (KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
            raise ProviderError(f"Model provider returned invalid tool calls: {exc}") from exc

        if not calls and (not isinstance(content, str) or not content.strip()):
            raise ProviderError("Model provider returned an empty response.")
        return ProviderResponse(
            content=content.strip() if isinstance(content, str) and content.strip() else None,
            tool_calls=tuple(calls),
            usage=usage,
        )

    @staticmethod
    def _parse_usage(raw: Any) -> ProviderUsage | None:
        if not isinstance(raw, dict):
            return None

        def token_count(key: str) -> int | None:
            value = raw.get(key)
            if isinstance(value, bool) or not isinstance(value, int) or value < 0:
                return None
            return value

        prompt = token_count("prompt_tokens")
        completion = token_count("completion_tokens")
        total = token_count("total_tokens")
        if total is None and prompt is not None and completion is not None:
            total = prompt + completion
        if prompt is None and completion is None and total is None:
            return None
        return ProviderUsage(
            prompt_tokens=prompt,
            completion_tokens=completion,
            total_tokens=total,
        )

    async def generate(
        self,
        *,
        model: str,
        system_prompt: str,
        messages: list[dict[str, Any]],
        **options: Any,
    ) -> str:
        response = await self.complete(
            model=model,
            system_prompt=system_prompt,
            messages=messages,
            **options,
        )
        if response.content is None:
            raise ProviderError("Model provider requested tools but no tool executor was configured.")
        return response.content
