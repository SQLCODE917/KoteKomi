"""llama-server implementation of the ModelRuntime Ports."""

from __future__ import annotations

import hashlib
import json
import re
import threading
import time
from dataclasses import dataclass, fields, replace
from pathlib import Path
from typing import cast
from urllib.parse import urlencode, urlsplit, urlunsplit

from kotekomi_application import (
    ExecutionSetting,
    ModelExecutionReceipt,
    ModelIdentitySnapshot,
    ModelInputInspectionRequest,
    ModelInputMeasurement,
    ModelRuntimeBusyError,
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
from kotekomi_domain import ModelInputAdmissionStatus
from kotekomi_domain.models import JsonValue

from kotekomi_adapters.model_http import (
    JsonHttpClient,
    LocalDeadlineJsonHttpClient,
    UrllibJsonHttpClient,
    error_message,
    parse_json_array,
    parse_json_object,
    required_list,
    required_object,
    required_string,
)

ADAPTER_NAME = "llama_server"


@dataclass(frozen=True)
class LlamaServerNativeConfig:
    weights_path: Path
    weights_sha256: str
    template_sha256: str
    build_info: str

    def __post_init__(self) -> None:
        if not self.weights_path.is_absolute() or not self.build_info.strip():
            raise ValueError(
                "Native llama-server requires an absolute weights path and a build pin."
            )
        for digest in (self.weights_sha256, self.template_sha256):
            if re.fullmatch(r"[a-f0-9]{64}", digest) is None:
                raise ValueError("Native llama-server weights and template pins must be SHA-256.")


@dataclass(frozen=True)
class _NativeContext:
    loaded_limit: int
    template_digest: str
    bos: str
    eos: str


@dataclass(frozen=True)
class _PreparedInput:
    measurement: ModelInputMeasurement
    context: _NativeContext
    tokens: tuple[int, ...]


class _TaskInput(threading.local):
    prepared: _PreparedInput | None = None


class LlamaServerModelRuntime:
    def __init__(
        self,
        *,
        endpoint: str,
        model: str,
        timeout_seconds: float,
        context_tokens: int,
        max_output_tokens: int,
        http_client: JsonHttpClient | None = None,
        native: LlamaServerNativeConfig | None = None,
    ) -> None:
        self.endpoint = endpoint.rstrip("/")
        self.model = model
        self.timeout_seconds = timeout_seconds
        self.context_tokens = context_tokens
        self.max_output_tokens = max_output_tokens
        self.native = native
        if native is not None:
            address = urlsplit(self.endpoint)
            if (
                address.scheme != "http"
                or address.hostname not in {"127.0.0.1", "::1"}
                or address.port is None
                or address.path
                or address.username is not None
                or address.password is not None
                or address.query
                or address.fragment
            ):
                raise ValueError("Native llama-server requires a loopback HTTP root URL and port.")
        self.http_client = http_client or (
            LocalDeadlineJsonHttpClient() if native is not None else UrllibJsonHttpClient()
        )
        self._task_input = _TaskInput()
        self._execution = threading.Lock()
        self._weight_lock = threading.Lock()
        self._weight_version: tuple[int, ...] | None = None

    def check_readiness(self) -> ModelRuntimeStatus:
        if self.native is not None:
            return self._native_readiness()
        try:
            models_response = self.http_client.request(
                method="GET",
                url=f"{self.endpoint}/models",
                payload=None,
                timeout_seconds=self.timeout_seconds,
            )
            if models_response.status_code != 200:
                raise ModelRuntimeResponseError(
                    f"llama-server HTTP {models_response.status_code}: "
                    f"{error_message(models_response.body)}"
                )
            model_states = _model_states(models_response.body)
            model_state = model_states.get(self.model)
            if model_state is None:
                return self._status(
                    reachable=True,
                    model_available=False,
                    model_state=None,
                    idle_slots=0,
                    total_slots=0,
                    error_code="model_unavailable",
                    error_message=f"Configured model is unavailable: {self.model}.",
                )
            if model_state == "unloaded":
                return self._status(
                    reachable=True,
                    model_available=True,
                    model_state=model_state,
                    idle_slots=0,
                    total_slots=0,
                )
            if model_state != "loaded":
                return self._status(
                    reachable=True,
                    model_available=True,
                    model_state=model_state,
                    idle_slots=0,
                    total_slots=0,
                    error_code="model_not_loaded",
                    error_message=f"Configured model is {model_state}: {self.model}.",
                )
            slots_response = self.http_client.request(
                method="GET",
                url=self._slots_url(),
                payload=None,
                timeout_seconds=self.timeout_seconds,
            )
            if slots_response.status_code != 200:
                raise ModelRuntimeResponseError(
                    f"llama-server slots HTTP {slots_response.status_code}: "
                    f"{error_message(slots_response.body)}"
                )
            idle_slots, total_slots = _slot_counts(slots_response.body)
            if idle_slots == 0:
                return self._status(
                    reachable=True,
                    model_available=True,
                    model_state=model_state,
                    idle_slots=idle_slots,
                    total_slots=total_slots,
                    error_code="runtime_busy",
                    error_message="Managed llama-server has no idle inference slot.",
                )
            return self._status(
                True,
                True,
                model_state,
                idle_slots,
                total_slots,
            )
        except ModelRuntimeError as exc:
            return self._status(
                reachable=not isinstance(exc, ModelRuntimeUnavailableError),
                model_available=False,
                model_state=None,
                idle_slots=0,
                total_slots=0,
                error_code=_error_code(exc),
                error_message=str(exc),
            )

    @property
    def configured_identity(self) -> ModelIdentitySnapshot:
        native = self._native_config()
        return ModelIdentitySnapshot(
            name=self.model,
            weights_digest=native.weights_sha256,
            runtime=ADAPTER_NAME,
            tokenizer_id=self.tokenizer_id,
            determinism_settings=(
                ExecutionSetting("prompt_template_sha256", native.template_sha256),
                ExecutionSetting("server_build", native.build_info),
                ExecutionSetting("tokenizer_add_special", False),
                ExecutionSetting("tokenizer_parse_special", True),
                ExecutionSetting("weights_identity", "verified_local_file"),
            ),
        )

    @property
    def tokenizer_id(self) -> str:
        config = self._native_config()
        return f"llama_server_gguf_pretokenized_v1:{config.build_info}:{config.weights_sha256}"

    @property
    def task_deadline_seconds(self) -> float:
        return self.timeout_seconds

    def close(self) -> None:
        self._task_input.prepared = None

    def count_tokens(self, rendered_input: bytes) -> int:
        return len(self._prepare(rendered_input).tokens)

    def inspect_model_input(self, request: ModelInputInspectionRequest) -> ModelInputMeasurement:
        self._task_input.prepared = None
        if request.model_identity != self.configured_identity:
            raise ModelRuntimeResponseError(
                "Native llama-server input identity differs from its profile."
            )
        prepared = self._prepare(request.logical_input)
        self._task_input.prepared = prepared
        return prepared.measurement

    def run_model_task(self, task: ModelTaskRequest) -> ModelTaskResponse:
        deadline = time.monotonic() + self.timeout_seconds
        prepared, self._task_input.prepared = self._task_input.prepared, None
        admission = task.input_admission
        if admission.status is not ModelInputAdmissionStatus.READY:
            raise ModelRuntimeResponseError(
                "Native llama-server task input admission is not ready."
            )
        logical_digest = hashlib.sha256(task.rendered_input).hexdigest()
        if (
            prepared is None
            or task.execution_spec.model_identity != self.configured_identity
            or task.extraction_task_id != admission.extraction_task_id
            or task.execution_spec.model_profile_id != admission.model_profile_id
            or task.rendered_input_digest != logical_digest
            or task.execution_spec.rendered_input_digest != logical_digest
            or prepared.measurement.logical_input_digest != logical_digest
            or admission.configured_context_limit != self.context_tokens
            or admission.reserved_output_tokens != self.max_output_tokens
            or any(
                getattr(admission, field.name) != getattr(prepared.measurement, field.name)
                for field in fields(ModelInputMeasurement)
            )
        ):
            raise ModelRuntimeResponseError(
                "Native llama-server request differs from its admission."
            )
        settings = _native_generation_settings(task, self.max_output_tokens)
        if not self._execution.acquire(blocking=False):
            raise ModelRuntimeBusyError("Native llama-server task execution is busy.")
        try:
            if self._native_context(deadline) != prepared.context:
                raise ModelRuntimeResponseError(
                    "Native llama-server context changed after admission."
                )
            raw = self._native_request(
                "/completion",
                deadline,
                {
                    **settings,
                    "prompt": list(prepared.tokens),
                    "stream": False,
                    "cache_prompt": False,
                    "id_slot": 0,
                },
            )
        finally:
            self._execution.release()
        response = parse_json_object(raw, "Native llama-server completion")
        return self._task_response(response, task, settings, len(prepared.tokens))

    def _task_response(
        self,
        response: dict[str, object],
        task: ModelTaskRequest,
        settings: dict[str, JsonValue],
        token_count: int,
    ) -> ModelTaskResponse:
        label = "Native llama-server completion"
        if response.get("model") != self.model:
            raise ModelRuntimeResponseError(f"{label} returned a different model identity.")
        timing = required_object(response, "timings", label)
        # The full request count binds to admission. Timing counters describe
        # backend work and may report a reused prefix even with cache_prompt=False.
        if _native_int(response, "tokens_evaluated") != token_count:
            raise ModelRuntimeResponseError(f"{label} prompt token count differs from admission.")
        if any(not 0 <= _native_int(timing, key) <= token_count for key in ("prompt_n", "cache_n")):
            raise ModelRuntimeResponseError(f"{label} prompt timing count is out of bounds.")
        applied = required_object(response, "generation_settings", label)
        if any(
            isinstance(applied.get(key), bool) or applied.get(key) != value
            for key, value in settings.items()
        ):
            raise ModelRuntimeResponseError(f"{label} generation settings differ from the request.")
        if (
            response.get("truncated") is not False
            or response.get("stop") is not True
            or response.get("stop_type") != "eos"
        ):
            raise ModelRuntimeResponseError(f"{label} did not finish with an untruncated EOS.")
        output_count = _native_int(response, "tokens_predicted")
        limit = settings["n_predict"]
        assert type(limit) is int
        if not 0 < output_count <= limit:
            raise ModelRuntimeResponseError(f"{label} output token count is out of bounds.")
        return ModelTaskResponse(
            raw_output=required_string(response, "content", label).encode(),
            execution_receipt=ModelExecutionReceipt(
                model_identity_digest=model_identity_snapshot_digest(self.configured_identity),
                generation_parameters_digest=generation_parameters_digest(
                    task.execution_spec.generation_parameters
                ),
                rendered_input_digest=task.rendered_input_digest,
                input_token_count=token_count,
                output_token_count=output_count,
            ),
        )

    def _prepare(self, raw: bytes) -> _PreparedInput:
        deadline = time.monotonic() + self.timeout_seconds
        context = self._native_context(deadline)
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ModelRuntimeResponseError("Native llama-server input is not UTF-8.") from exc
        rendered = parse_json_object(
            self._native_request(
                "/apply-template",
                deadline,
                {
                    "messages": [{"role": "user", "content": text}],
                    "add_generation_prompt": True,
                    "chat_template_kwargs": {"enable_thinking": False},
                },
            ),
            "Native llama-server template response",
        )
        prompt = required_string(rendered, "prompt", "Native llama-server template response")
        payload = parse_json_object(
            self._native_request(
                "/tokenize",
                deadline,
                {"content": prompt, "parse_special": True, "add_special": False},
            ),
            "Native llama-server tokenizer response",
        )
        tokens = required_list(payload, "tokens", "Native llama-server tokenizer response")
        if not tokens or any(type(token) is not int or token < 0 for token in tokens):
            raise ModelRuntimeResponseError("Native llama-server returned invalid input token IDs.")
        token_ids = tuple(cast(list[int], tokens))
        instance = json.dumps(
            [
                self.model,
                self.tokenizer_id,
                context.template_digest,
                context.loaded_limit,
                context.bos,
                context.eos,
            ],
            separators=(",", ":"),
        ).encode()
        # The formatted provider input is the exact token vector, not the logical text.
        formatted = json.dumps(token_ids, separators=(",", ":")).encode()
        return _PreparedInput(
            ModelInputMeasurement(
                model_identity_digest=model_identity_snapshot_digest(self.configured_identity),
                runtime_identity=ADAPTER_NAME,
                model_instance_id=hashlib.sha256(instance).hexdigest(),
                tokenizer_id=self.tokenizer_id,
                prompt_template_identity=f"sha256:{context.template_digest}",
                logical_input_digest=hashlib.sha256(raw).hexdigest(),
                formatted_input_digest=hashlib.sha256(formatted).hexdigest(),
                formatted_input_token_count=len(token_ids),
                loaded_context_limit=context.loaded_limit,
            ),
            context,
            token_ids,
        )

    def _native_config(self) -> LlamaServerNativeConfig:
        if self.native is None:
            raise ModelRuntimeResponseError(
                "Managed llama-server readiness has no native task transport."
            )
        return self.native

    def _native_context(self, deadline: float) -> _NativeContext:
        native = self._native_config()
        self._verify_weights(native)
        label = "Native llama-server properties"
        props = parse_json_object(self._native_request("/props", deadline), label)
        if (
            props.get("model_alias") != self.model
            or props.get("model_path") != str(native.weights_path)
            or props.get("build_info") != native.build_info
        ):
            raise ModelRuntimeResponseError(
                f"{label} do not match the configured model path and build."
            )
        template = required_string(props, "chat_template", label)
        template_digest = hashlib.sha256(template.encode()).hexdigest()
        if template_digest != native.template_sha256:
            raise ModelRuntimeResponseError(f"{label} report a different active chat template.")
        defaults = required_object(props, "default_generation_settings", label)
        context = _native_int(defaults, "n_ctx")
        if context <= 0 or _native_int(props, "total_slots") != 1:
            raise ModelRuntimeResponseError(
                f"{label} require a positive context and a single slot."
            )
        return _NativeContext(
            context,
            template_digest,
            required_string(props, "bos_token", label),
            required_string(props, "eos_token", label),
        )

    def _verify_weights(self, native: LlamaServerNativeConfig) -> None:
        with self._weight_lock:
            try:
                before = _file_version(native.weights_path)
                if self._weight_version is None:
                    with native.weights_path.open("rb") as file:
                        digest = hashlib.file_digest(file, "sha256").hexdigest()
                    if (
                        before != _file_version(native.weights_path)
                        or digest != native.weights_sha256
                    ):
                        raise ModelRuntimeResponseError(
                            "Native llama-server weights do not match their pin."
                        )
                    self._weight_version = before
                elif before != self._weight_version:
                    raise ModelRuntimeResponseError(
                        "Native llama-server weights changed after verification."
                    )
            except OSError as exc:
                raise ModelRuntimeResponseError(
                    "Native llama-server weights could not be verified."
                ) from exc

    def _native_request(
        self, path: str, deadline: float, payload: dict[str, JsonValue] | None = None
    ) -> str:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise ModelRuntimeDeadlineExceeded("Native llama-server task deadline exceeded.")
        response = self.http_client.request(
            method="GET" if payload is None else "POST",
            url=f"{self.endpoint}{path}",
            payload=payload,
            timeout_seconds=remaining,
        )
        if response.status_code != 200:
            # This exception can become a durable terminal ModelRun record.
            message = f"Native llama-server {path} HTTP {response.status_code}: request rejected."
            raise ModelRuntimeResponseError(message, safe_failure_message=message)
        return response.body

    def _native_readiness(self) -> ModelRuntimeStatus:
        deadline = time.monotonic() + self.timeout_seconds
        try:
            context = self._native_context(deadline)
            idle, total = _slot_counts(self._native_request("/slots", deadline))
            if total != 1:
                raise ModelRuntimeResponseError("Native llama-server slot inventory changed.")
        except ModelRuntimeError as exc:
            return self._status(
                not isinstance(exc, ModelRuntimeUnavailableError),
                False,
                None,
                0,
                0,
                _error_code(exc),
                str(exc),
            )
        status = self._status(
            True,
            True,
            "loaded",
            idle,
            total,
            None if idle else "runtime_busy",
            None if idle else "Native llama-server has no idle inference slot.",
        )
        return replace(
            status,
            configured_context_limit=self.context_tokens,
            loaded_context_limit=context.loaded_limit,
            effective_context_limit=min(self.context_tokens, context.loaded_limit),
        )

    def _status(
        self,
        reachable: bool,
        model_available: bool,
        model_state: str | None,
        idle_slots: int,
        total_slots: int,
        error_code: str | None = None,
        error_message: str | None = None,
    ) -> ModelRuntimeStatus:
        return ModelRuntimeStatus(
            adapter=ADAPTER_NAME,
            endpoint=self.endpoint,
            model=self.model,
            reachable=reachable,
            model_available=model_available,
            model_state=model_state,
            idle_slots=idle_slots,
            total_slots=total_slots,
            ready=reachable
            and model_available
            and (model_state == "unloaded" or (model_state == "loaded" and idle_slots > 0)),
            error_code=error_code,
            error_message=error_message,
        )

    def _slots_url(self) -> str:
        parsed = urlsplit(self.endpoint)
        if parsed.path != "/v1":
            raise ModelRuntimeResponseError(
                "llama-server endpoint must end with /v1 for managed-router slot checks."
            )
        query = urlencode({"model": self.model, "autoload": "false"})
        return urlunsplit((parsed.scheme, parsed.netloc, "/slots", query, ""))


def _model_states(body: str) -> dict[str, str]:
    payload = parse_json_object(body, "llama-server models")
    model_values = required_list(payload, "data", "llama-server models")
    result: dict[str, str] = {}
    for index, model_value in enumerate(model_values):
        if not isinstance(model_value, dict):
            raise ModelRuntimeResponseError(f"llama-server models.data[{index}] must be an object.")
        model = cast(dict[str, object], model_value)
        model_id = required_string(model, "id", f"llama-server models.data[{index}]")
        status = required_object(model, "status", f"llama-server models.data[{index}]")
        result[model_id] = required_string(
            status,
            "value",
            f"llama-server models.data[{index}].status",
        )
    return result


def _slot_counts(body: str) -> tuple[int, int]:
    slots = parse_json_array(body, "llama-server slots")
    idle_slots = 0
    for index, value in enumerate(slots):
        if not isinstance(value, dict):
            raise ModelRuntimeResponseError(f"llama-server slots[{index}] must be an object.")
        slot = cast(dict[str, object], value)
        is_processing = slot.get("is_processing")
        if not isinstance(is_processing, bool):
            raise ModelRuntimeResponseError(
                f"llama-server slots[{index}].is_processing must be a boolean."
            )
        if not is_processing:
            idle_slots += 1
    return idle_slots, len(slots)


def _error_code(exc: ModelRuntimeError) -> str:
    if isinstance(exc, ModelRuntimeUnavailableError):
        return "runtime_unavailable"
    return "runtime_response_error"


def _native_int(payload: dict[str, object], key: str) -> int:
    value = payload.get(key)
    if type(value) is not int:
        raise ModelRuntimeResponseError(f"Native llama-server {key} must be an integer.")
    return value


def _file_version(path: Path) -> tuple[int, ...]:
    info = path.stat()
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_ctime_ns


def _native_generation_settings(task: ModelTaskRequest, ceiling: int) -> dict[str, JsonValue]:
    values = {setting.key: setting.value for setting in task.execution_spec.generation_parameters}
    limit, seed, temperature = (
        values.get("max_output_tokens"),
        values.get("seed"),
        values.get("temperature"),
    )
    if (
        values.keys() != {"max_output_tokens", "seed", "temperature"}
        or type(limit) is not int
        or not 0 < limit <= ceiling
        or type(seed) is not int
        or not 0 <= seed < 2**32 - 1
        or type(temperature) not in {int, float}
        or isinstance(temperature, bool)
        or not isinstance(temperature, int | float)
        or temperature < 0
    ):
        raise ModelRuntimeResponseError("Invalid native llama-server generation settings.")
    return {"n_predict": limit, "seed": seed, "temperature": temperature}
