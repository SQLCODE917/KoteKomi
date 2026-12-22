"""OpenAI Responses implementation of the Application Layer's ModelTaskRuntime Port."""

from __future__ import annotations

import asyncio
import hashlib
import json
import math
import os
import uuid
from typing import Literal

import httpx
from kotekomi_application import (
    ModelExecutionReceipt,
    ModelIdentitySnapshot,
    ModelInputInspectionRequest,
    ModelInputMeasurement,
    ModelRuntimeDeadlineExceeded,
    ModelRuntimeError,
    ModelRuntimeResponseError,
    ModelRuntimeStatus,
    ModelRuntimeUnavailableError,
    ModelTaskRequest,
    ModelTaskResponse,
    generation_parameters_digest,
    model_identity_snapshot_digest,
)
from kotekomi_application.token_measurement import (
    observe_token_measurement,
    token_measurement_purpose,
)
from kotekomi_domain import ModelInputAdmissionStatus
from pydantic import BaseModel, ConfigDict, Field, ValidationError

from .openai_budget import OpenAIExperimentBudget, OpenAIProviderFailure, OpenAIProviderPhase

OPENAI_ENDPOINT = "https://api.openai.com/v1"
OPENAI_MODEL = "gpt-5.4-mini-2026-03-17"
OPENAI_SHORT_ANSWER_LIMIT = 16
_CONTEXT_LIMIT = 400_000
_TEMPLATE = "openai_responses_string_input_v1"
_OPERATIONS: dict[str, OpenAIProviderPhase] = {
    f"/models/{OPENAI_MODEL}": "readiness",
    "/responses/input_tokens": "token counting",
    "/responses": "generation",
}


class _Envelope(BaseModel):
    model_config = ConfigDict(strict=True)


class _ErrorDetails(_Envelope):
    code: str | None = None
    type: str | None = None


class _ErrorResponse(_Envelope):
    error: _ErrorDetails


_LIMIT_REASONS = frozenset(
    {
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
        "insufficient_quota",
        "rate_limit_exceeded",
        "rate_limit_error",
        "slow_down",
    }
)


def _limit_reason(body: bytes) -> str:
    # A specific billing code can accompany the broader insufficient_quota type.
    try:
        error = _ErrorResponse.model_validate_json(body).error
    except ValidationError:
        return "unknown"
    for value in (error.code, error.type):
        if value is not None and value in _LIMIT_REASONS:
            return value
    return "unknown"


class _Model(_Envelope):
    id: str
    object: Literal["model"]


class _Count(_Envelope):
    object: Literal["response.input_tokens"]
    input_tokens: int = Field(ge=0)


class _Part(_Envelope):
    type: Literal["output_text"]
    text: str = Field(min_length=1)


class _Message(_Envelope):
    type: Literal["message"]
    role: Literal["assistant"]
    status: Literal["completed"]
    content: list[_Part] = Field(min_length=1, max_length=1)


class _Usage(_Envelope):
    input_tokens: int = Field(ge=0)
    output_tokens: int = Field(ge=0)


class _Response(_Envelope):
    object: Literal["response"]
    model: str
    status: Literal["completed"]
    error: None = None
    incomplete_details: None = None
    output: list[_Message] = Field(min_length=1, max_length=1)
    usage: _Usage


class OpenAIModelRuntime:
    """Bind one pinned model to its token counts, execution settings and receipts."""

    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        timeout_seconds: float,
        context_tokens: int,
        max_output_tokens: int,
        budget: OpenAIExperimentBudget | None = None,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        if endpoint != OPENAI_ENDPOINT or model != OPENAI_MODEL:
            raise ValueError("OpenAI requires the pinned model and official HTTPS endpoint.")
        if not math.isfinite(timeout_seconds) or timeout_seconds <= 0:
            raise ValueError("OpenAI requires a positive finite timeout.")
        if not OPENAI_SHORT_ANSWER_LIMIT <= max_output_tokens <= 128_000 or context_tokens <= 0:
            raise ValueError("Invalid OpenAI token limits.")
        self.context_tokens = context_tokens
        self.max_output_tokens = max_output_tokens
        self._timeout = timeout_seconds
        self._budget = budget
        self._transport = transport
        self._counts: dict[str, int] = {}
        self._measurement_scope = uuid.uuid4().hex

    @property
    def tokenizer_id(self) -> str:
        return f"openai_responses_input_tokens_v1:{OPENAI_MODEL}"

    @property
    def configured_identity(self) -> ModelIdentitySnapshot:
        return ModelIdentitySnapshot(
            name=OPENAI_MODEL, runtime="openai", weights_digest=None, tokenizer_id=self.tokenizer_id
        )

    @property
    def task_deadline_seconds(self) -> float:
        return self._timeout

    async def _send(self, route: str, payload: dict[str, object] | None) -> httpx.Response:
        key = os.environ.get("OPENAI_API_KEY", "")
        if not key or not key.isascii() or not key.isprintable() or " " in key:
            raise self._provider_error(
                _OPERATIONS[route],
                "credential_unavailable",
                "Set OPENAI_API_KEY for the OpenAI profile.",
                ModelRuntimeUnavailableError,
            )
        async with (
            asyncio.timeout(self._timeout),
            httpx.AsyncClient(
                transport=self._transport, timeout=None, follow_redirects=False, trust_env=False
            ) as client,
        ):
            return await client.request(
                "GET" if payload is None else "POST",
                OPENAI_ENDPOINT + route,
                headers={"Authorization": "Bearer " + key},
                json=payload,
            )

    def _request[T: _Envelope](
        self, route: str, envelope: type[T], payload: dict[str, object] | None = None
    ) -> T:
        if self._budget and self._budget.stopped:
            raise ModelRuntimeResponseError(
                "OpenAI experiment stopped.", safe_failure_message=self._budget.failure
            )
        return self._validated_request(route, envelope, payload)

    def _validated_request[T: _Envelope](
        self, route: str, envelope: type[T], payload: dict[str, object] | None
    ) -> T:
        # Never propagate provider error bodies, request headers or Pydantic input previews.
        operation = _OPERATIONS[route]
        try:
            response = asyncio.run(self._send(route, payload))
            status = response.status_code
            if status == 429:
                reason = _limit_reason(response.content)
                raise self._provider_error(
                    operation,
                    f"http_429:{reason}",
                    f"OpenAI returned HTTP 429 during {operation} ({reason}).",
                )
            if status in {401, 403, 404, 503}:
                raise self._provider_error(
                    operation,
                    f"http_{status}",
                    f"OpenAI returned HTTP {status} during {operation}.",
                )
            if status != 200:
                raise self._provider_error(
                    operation,
                    "unexpected_http_status",
                    f"OpenAI returned an unexpected HTTP status during {operation}.",
                )
            return envelope.model_validate_json(response.content)
        except TimeoutError:
            raise self._provider_error(
                operation,
                "deadline",
                f"OpenAI request exceeded its deadline during {operation}.",
                ModelRuntimeDeadlineExceeded,
            ) from None
        except httpx.TimeoutException:
            raise self._provider_error(
                operation,
                "timeout",
                f"OpenAI request timed out during {operation}.",
                ModelRuntimeUnavailableError,
            ) from None
        except httpx.TransportError:
            raise self._provider_error(
                operation,
                "connection",
                f"OpenAI connection failed during {operation}.",
                ModelRuntimeUnavailableError,
            ) from None
        except httpx.HTTPError:
            raise self._provider_error(
                operation,
                "http_transport",
                f"OpenAI request failed during {operation}.",
                ModelRuntimeUnavailableError,
            ) from None
        except ValidationError:
            raise self._provider_error(
                operation,
                "invalid_response",
                f"Invalid or incomplete OpenAI response during {operation}.",
            ) from None

    def _provider_error(
        self,
        phase: OpenAIProviderPhase,
        category: str,
        message: str,
        error_type: type[ModelRuntimeError] = ModelRuntimeResponseError,
    ) -> ModelRuntimeError:
        if self._budget:
            self._budget.provider_failure = OpenAIProviderFailure(phase, category)
            self._budget.failure = message
            self._budget.stopped = True
        return error_type(message, safe_failure_message=message)

    def check_readiness(self) -> ModelRuntimeStatus:
        try:
            model = self._request(f"/models/{OPENAI_MODEL}", _Model)
            if model.id != OPENAI_MODEL:
                raise self._provider_error(
                    "readiness",
                    "model_identity_mismatch",
                    "OpenAI model identity mismatch during readiness.",
                )
        except ModelRuntimeError as error:
            return ModelRuntimeStatus(
                adapter="openai",
                endpoint=OPENAI_ENDPOINT,
                model=OPENAI_MODEL,
                reachable=isinstance(error, ModelRuntimeResponseError),
                model_available=False,
                model_state=None,
                idle_slots=None,
                total_slots=None,
                ready=False,
                error_code="model_unavailable",
                error_message=str(error),
            )
        return ModelRuntimeStatus(
            adapter="openai",
            endpoint=OPENAI_ENDPOINT,
            model=OPENAI_MODEL,
            reachable=True,
            model_available=True,
            model_state="available",
            idle_slots=None,
            total_slots=None,
            ready=True,
            configured_context_limit=self.context_tokens,
            loaded_context_limit=_CONTEXT_LIMIT,
            effective_context_limit=min(self.context_tokens, _CONTEXT_LIMIT),
        )

    @staticmethod
    def _input(logical: bytes) -> dict[str, object]:
        try:
            return {"model": OPENAI_MODEL, "input": logical.decode("utf-8")}
        except UnicodeDecodeError:
            raise ModelRuntimeResponseError("OpenAI input must be UTF-8.") from None

    def count_tokens(self, rendered_input: bytes) -> int:
        count, _ = self._measure_input(rendered_input)
        return count

    def _measure_input(self, logical_input: bytes) -> tuple[int, str]:
        payload = self._input(logical_input)
        formatted = json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
        formatted_digest = hashlib.sha256(formatted).hexdigest()
        cached = self._counts.get(formatted_digest)

        def count_exact() -> int:
            if cached is not None:
                return cached
            return self._request("/responses/input_tokens", _Count, payload).input_tokens

        count = observe_token_measurement(
            count_exact,
            runtime="openai",
            scope=self._measurement_scope,
            model_instance=OPENAI_MODEL,
            tokenizer_id=self.tokenizer_id,
            format_identity=_TEMPLATE,
            logical_digest=hashlib.sha256(logical_input).hexdigest(),
            measured_digest=formatted_digest,
            cache="hit" if cached is not None else "miss",
        )
        if cached is None:
            if len(self._counts) >= 128:
                self._counts.pop(next(iter(self._counts)))
            self._counts[formatted_digest] = count
        return count, formatted_digest

    def inspect_model_input(self, request: ModelInputInspectionRequest) -> ModelInputMeasurement:
        if request.model_identity != self.configured_identity:
            raise ModelRuntimeResponseError("OpenAI inspection identity mismatch.")
        count, formatted_digest = self._measure_input(request.logical_input)
        return ModelInputMeasurement(
            model_identity_digest=model_identity_snapshot_digest(self.configured_identity),
            runtime_identity="openai",
            model_instance_id=OPENAI_MODEL,
            tokenizer_id=self.tokenizer_id,
            prompt_template_identity=_TEMPLATE,
            logical_input_digest=request.logical_input_digest,
            formatted_input_digest=formatted_digest,
            formatted_input_token_count=count,
            loaded_context_limit=_CONTEXT_LIMIT,
        )

    def run_model_task(self, task: ModelTaskRequest) -> ModelTaskResponse:
        spec = task.execution_spec
        admission = task.input_admission
        settings = {item.key: item.value for item in spec.generation_parameters}
        limit = settings.get("max_output_tokens")
        if (
            set(settings) != {"max_output_tokens", "reasoning_effort"}
            or settings["reasoning_effort"] != "none"
            or type(limit) is not int
            or not OPENAI_SHORT_ANSWER_LIMIT <= limit <= self.max_output_tokens
        ):
            raise ModelRuntimeResponseError("Unsupported OpenAI generation settings.")
        digest = hashlib.sha256(task.rendered_input).hexdigest()
        if (
            spec.model_identity != self.configured_identity
            or digest != spec.rendered_input_digest
            or digest != task.rendered_input_digest
            or digest != admission.logical_input_digest
            or task.extraction_task_id != admission.extraction_task_id
            or spec.model_profile_id != admission.model_profile_id
            or admission.status != ModelInputAdmissionStatus.READY
            or admission.configured_context_limit != self.context_tokens
            or admission.reserved_output_tokens != self.max_output_tokens
        ):
            raise ModelRuntimeResponseError("OpenAI task does not match a ready admission.")
        with token_measurement_purpose("generation_recheck"):
            measurement = self.inspect_model_input(
                ModelInputInspectionRequest(spec.model_identity, task.rendered_input, digest)
            )
        if (
            measurement.model_identity_digest != admission.model_identity_digest
            or measurement.runtime_identity != admission.runtime_identity
            or measurement.model_instance_id != admission.model_instance_id
            or measurement.tokenizer_id != admission.tokenizer_id
            or measurement.prompt_template_identity != admission.prompt_template_identity
            or measurement.formatted_input_digest != admission.formatted_input_digest
            or measurement.formatted_input_token_count != admission.formatted_input_token_count
            or measurement.loaded_context_limit != admission.loaded_context_limit
        ):
            raise ModelRuntimeResponseError("OpenAI input measurement differs from admission.")
        if self._budget:
            self._budget.reserve(self.context_tokens, limit)
        response = self._request(
            "/responses",
            _Response,
            {
                **self._input(task.rendered_input),
                "store": False,
                "reasoning": {"effort": "none"},
                "max_output_tokens": limit,
            },
        )
        if response.model != OPENAI_MODEL or response.usage.output_tokens > limit:
            raise self._provider_error(
                "generation",
                "response_limits",
                "OpenAI response violated model or token limits during generation.",
            )
        if self._budget:
            self._budget.settle(response.usage.input_tokens, response.usage.output_tokens)
        return ModelTaskResponse(
            raw_output=response.output[0].content[0].text.encode("utf-8"),
            execution_receipt=ModelExecutionReceipt(
                model_identity_digest=measurement.model_identity_digest,
                generation_parameters_digest=generation_parameters_digest(
                    spec.generation_parameters
                ),
                rendered_input_digest=digest,
                input_token_count=response.usage.input_tokens,
                output_token_count=response.usage.output_tokens,
            ),
        )
