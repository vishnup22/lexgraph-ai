"""Chat-completion backend for OpenAI-compatible endpoints (hosted or self-hosted: vLLM,
Ollama, and providers that expose ``/v1/chat/completions``).

Bounded retries on 408/429/5xx and transport errors, honouring ``Retry-After``; 4xx other
than 408/429 fail immediately. The API key is sent only as a header and never logged.
"""

import asyncio
import os
import re
import time
from typing import Any, Protocol

import httpx2 as httpx
from pydantic import BaseModel, ConfigDict

from lexgraph.common.errors import LexGraphError
from lexgraph.gateway.config import ModelRoute

_RETRYABLE = frozenset({408, 429, 500, 502, 503, 504})
_MAX_RETRY_AFTER_SECONDS = 60.0


class ModelCallError(LexGraphError):
    """A model call failed after its bounded retries, or returned an unusable response."""


class ChatRequest(BaseModel):
    model_config = ConfigDict(frozen=True)

    system: str
    user: str
    json_schema: dict[str, Any] | None = None
    schema_name: str = "output"


class ChatResult(BaseModel):
    model_config = ConfigDict(frozen=True)

    text: str
    model_id: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    finish_reason: str | None
    attempts: int


class ChatBackend(Protocol):
    async def complete(self, route: ModelRoute, request: ChatRequest) -> ChatResult: ...


def _body(route: ModelRoute, request: ChatRequest) -> dict[str, Any]:
    body: dict[str, Any] = {
        "model": route.model_id,
        "temperature": route.temperature,
        "max_tokens": route.max_output_tokens,
        "messages": [
            {"role": "system", "content": request.system},
            {"role": "user", "content": request.user},
        ],
    }
    if request.json_schema is not None and route.supports_json_schema:
        body["response_format"] = {
            "type": "json_schema",
            "json_schema": {"name": request.schema_name, "schema": request.json_schema},
        }
    return body


def _model_id(payload: Any, route: ModelRoute) -> str:
    """The model the provider says it used. It is stored with every call, so it must be a
    plain identifier: anything else is a malformed response, not something to repair."""
    reported = str(payload.get("model") or route.model_id)
    if not re.fullmatch(r"[ -~]{1,200}", reported):
        raise ValueError("the model id is not printable ASCII of at most 200 characters")
    return reported


def _parse(payload: Any, route: ModelRoute, started: float, attempts: int) -> ChatResult:
    try:
        choice = payload["choices"][0]
        usage = payload.get("usage") or {}
        text = choice["message"]["content"]
        if not isinstance(text, str):
            raise TypeError("content is not text")
        return ChatResult(
            text=text,
            model_id=_model_id(payload, route),
            input_tokens=int(usage.get("prompt_tokens", 0)),
            output_tokens=int(usage.get("completion_tokens", 0)),
            latency_ms=int((time.monotonic() - started) * 1000),
            finish_reason=choice.get("finish_reason"),
            attempts=attempts,
        )
    except (KeyError, IndexError, TypeError, ValueError, AttributeError) as error:
        raise ModelCallError(f"malformed completion response: {error}") from error


class OpenAICompatibleChat:
    def __init__(self, client: httpx.AsyncClient, *, base_delay_seconds: float = 1.0) -> None:
        self._client = client
        self._base_delay = base_delay_seconds

    async def complete(self, route: ModelRoute, request: ChatRequest) -> ChatResult:
        url = str(route.base_url).rstrip("/") + "/chat/completions"
        headers = {}
        if route.api_key_env:
            key = os.environ.get(route.api_key_env)
            if not key:
                raise ModelCallError(f"environment variable {route.api_key_env} is not set")
            headers["Authorization"] = f"Bearer {key}"
        started, last = time.monotonic(), "no attempt made"
        for attempt in range(1, route.max_attempts + 1):
            try:
                response = await self._client.post(
                    url, json=_body(route, request), headers=headers, timeout=route.timeout_seconds
                )
            except httpx.TransportError as error:
                last = f"{type(error).__name__}"
                await self._sleep(attempt, None, route)
                continue
            if response.status_code == httpx.codes.OK:
                return _parse(response.json(), route, started, attempt)
            last = f"HTTP {response.status_code}"
            if response.status_code not in _RETRYABLE:
                break
            await self._sleep(attempt, response.headers.get("retry-after"), route)
        raise ModelCallError(f"{route.model_id}: call failed ({last})")

    async def _sleep(self, attempt: int, retry_after: str | None, route: ModelRoute) -> None:
        if attempt >= route.max_attempts:
            return
        if retry_after and retry_after.isdigit():
            delay = min(float(retry_after), _MAX_RETRY_AFTER_SECONDS)
        else:
            delay = self._base_delay * 2.0 ** (attempt - 1)
        await asyncio.sleep(delay)
