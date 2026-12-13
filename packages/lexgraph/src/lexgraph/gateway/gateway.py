"""The model gateway: the only path from agents to models.

``generate`` renders a versioned prompt, enforces the caller's budget before every call,
calls the role's route, and validates the output against a Pydantic model. Invalid output
gets a bounded number of corrective retries (``invalid_output_retries``); after that the
call fails. Output is never repaired or guessed. Every attempt is recorded as a
``ModelCallRecord`` for the audit trail.
"""

import json
from dataclasses import dataclass, field
from datetime import UTC, datetime

from pydantic import BaseModel, ConfigDict, ValidationError

from lexgraph.common.errors import BudgetExceededError
from lexgraph.common.hashing import sha256_text
from lexgraph.gateway.client import (
    ChatBackend,
    ChatRequest,
    ChatResult,
    ModelCallError,
    OpenAICompatibleChat,
)
from lexgraph.gateway.config import GatewayConfig, ModelRole
from lexgraph.gateway.prompts import PromptRegistry, RenderedPrompt

_CORRECTION = (
    "\n\nYour previous reply was rejected because it did not match the required JSON schema:"
    "\n{error}\nReply again with only a JSON object that matches the schema."
)


class ModelCallRecord(BaseModel):
    model_config = ConfigDict(frozen=True)

    prompt_key: str
    prompt_hash: str
    role: str
    model_id: str
    input_sha256: str
    output_sha256: str
    input_tokens: int
    output_tokens: int
    latency_ms: int
    attempts: int
    valid: bool
    error: str | None
    created_at: datetime


@dataclass(slots=True)
class Budget:
    """Per-workflow execution budget. A call reserves a slot before it is sent and is
    charged after it returns, so concurrent calls in one step cannot overrun the call limit
    (LEX-006 review). Token limits are checked against what was consumed."""

    max_calls: int
    max_input_tokens: int
    max_output_tokens: int
    calls: int = 0
    input_tokens: int = 0
    output_tokens: int = 0
    records: list[ModelCallRecord] = field(default_factory=list)
    in_flight: int = 0  # reserved, not yet charged; never persisted

    def check(self) -> None:
        if self.calls + self.in_flight >= self.max_calls:
            raise BudgetExceededError(f"model call budget exhausted ({self.max_calls} calls)")
        if self.input_tokens >= self.max_input_tokens:
            raise BudgetExceededError("input token budget exhausted")
        if self.output_tokens >= self.max_output_tokens:
            raise BudgetExceededError("output token budget exhausted")

    def charge(self, record: ModelCallRecord) -> None:
        self.calls += 1
        self.input_tokens += record.input_tokens
        self.output_tokens += record.output_tokens
        self.records.append(record)


class InvalidModelOutputError(ModelCallError):
    """The model did not produce schema-valid output within the allowed retries."""


class ModelGateway:
    def __init__(
        self, config: GatewayConfig, prompts: PromptRegistry, backend: ChatBackend
    ) -> None:
        # Fail at startup, not mid-workflow, when a prompt's role has no model route.
        missing = sorted(prompts.roles - config.routes.keys())
        if missing:
            raise ValueError(f"model routes missing for roles: {', '.join(missing)}")
        self._config = config
        self._prompts = prompts
        self._backend = backend

    @property
    def prompts(self) -> PromptRegistry:
        return self._prompts

    @property
    def attempts_per_call(self) -> int:
        """The most model calls one ``generate`` may make (corrective retries included)."""
        return self._config.invalid_output_retries + 1

    def model_id(self, role: ModelRole) -> str | None:
        """The model configured for ``role`` (recorded with derived text it produces)."""
        route = self._config.routes.get(role)
        return route.model_id if route else None

    def models(self) -> dict[str, str]:
        """Role -> configured model id, for experiment manifests. Any backend other than the
        production client is named MOCK, whatever its routes call it."""
        prefix = "" if isinstance(self._backend, OpenAICompatibleChat) else "MOCK:"
        return {role.value: prefix + r.model_id for role, r in self._config.routes.items()}

    async def generate[T: BaseModel](
        self,
        prompt: RenderedPrompt,
        output: type[T],
        budget: Budget,
    ) -> T:
        route = self._config.routes.get(prompt.role)
        if route is None:
            raise ModelCallError(f"no model route configured for role {prompt.role}")
        schema = output.model_json_schema()
        user = (
            prompt.user
            + "\n\nRespond with only a JSON object matching this schema:\n"
            + json.dumps(schema, sort_keys=True)
        )
        error: str | None = None
        for _attempt in range(self._config.invalid_output_retries + 1):
            budget.check()
            request = ChatRequest(
                system=prompt.system, user=user, json_schema=schema, schema_name=output.__name__
            )
            budget.in_flight += 1  # reserved with the check: no await in between
            try:
                result = await self._backend.complete(route, request)
            finally:
                budget.in_flight -= 1
            parsed, error = _validate(result.text, output)
            budget.charge(_record(prompt, request, result, error))
            if parsed is not None:
                return parsed
            user = user + _CORRECTION.format(error=error)
        raise InvalidModelOutputError(f"{prompt.key}: no schema-valid output ({error})")


def _validate[T: BaseModel](text: str, output: type[T]) -> tuple[T | None, str | None]:
    try:
        return output.model_validate_json(_strip_fence(text)), None
    except ValidationError as error:
        return None, str(error.errors(include_url=False, include_input=False))[:2000]


def _strip_fence(text: str) -> str:
    stripped = text.strip()
    if stripped.startswith("```") and stripped.endswith("```"):
        stripped = stripped.split("\n", 1)[1] if "\n" in stripped else ""
        stripped = stripped.removesuffix("```")
    return stripped


def _record(
    prompt: RenderedPrompt, request: ChatRequest, result: ChatResult, error: str | None
) -> ModelCallRecord:
    return ModelCallRecord(
        prompt_key=prompt.key,
        prompt_hash=prompt.content_hash,
        role=prompt.role.value,
        model_id=result.model_id,
        input_sha256=sha256_text(request.system + request.user),
        output_sha256=sha256_text(result.text),
        input_tokens=result.input_tokens,
        output_tokens=result.output_tokens,
        latency_ms=result.latency_ms,
        attempts=result.attempts,
        valid=error is None,
        error=error,
        created_at=datetime.now(UTC),
    )
