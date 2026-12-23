"""Pipeline composition for configured ModelRuntime Adapters."""

from __future__ import annotations

import hashlib
from typing import Protocol

from kotekomi_adapters import (
    LlamaServerModelRuntime,
    LMStudioModelRuntime,
    OllamaModelRuntime,
)
from kotekomi_adapters.openai_model_runtime import OPENAI_SHORT_ANSWER_LIMIT, OpenAIModelRuntime
from kotekomi_application import (
    ExecutionSetting,
    ModelExecutionReceipt,
    ModelIdentitySnapshot,
    ModelInputInspectionRequest,
    ModelInputMeasurement,
    ModelRuntimeReadiness,
    ModelRuntimeStatus,
    ModelTaskRequest,
    ModelTaskResponse,
    ModelTaskRuntime,
    generation_parameters_digest,
    model_identity_snapshot_digest,
)
from kotekomi_application.hybrid_event_trigger_preview import BOUNDED_ANSWER_MAX_OUTPUT_TOKENS
from kotekomi_application.hybrid_mention_interpretation import (
    HYBRID_MENTION_INTERPRETATION_SCHEMA_ID,
)
from kotekomi_application.hybrid_standing_fact_model_output import STANDING_FACT_SCHEMA_ID

from kotekomi_pipelines.config import ModelExecutionConfig


class ExecutableModelRuntime(ModelTaskRuntime, Protocol):
    def check_readiness(self) -> ModelRuntimeStatus: ...


class FixtureModelTaskRuntime:
    """An explicit deterministic runtime for Pipeline fixture tests."""

    def __init__(self, config: ModelExecutionConfig) -> None:
        self.config = config

    @property
    def configured_identity(self) -> ModelIdentitySnapshot:
        return ModelIdentitySnapshot(
            name=self.config.model,
            weights_digest=None,
            runtime="fixture",
            tokenizer_id="fixture_whitespace_tokenizer_v1",
        )

    @property
    def task_deadline_seconds(self) -> float:
        return self.config.timeout_seconds

    @property
    def tokenizer_id(self) -> str:
        return self.configured_identity.tokenizer_id

    def count_tokens(self, rendered_input: bytes) -> int:
        return len(rendered_input.decode("utf-8").split())

    def inspect_model_input(self, request: ModelInputInspectionRequest) -> ModelInputMeasurement:
        return ModelInputMeasurement(
            model_identity_digest=model_identity_snapshot_digest(request.model_identity),
            runtime_identity="fixture",
            model_instance_id=self.config.model,
            tokenizer_id=self.tokenizer_id,
            prompt_template_identity="fixture_no_prompt_template_v1",
            logical_input_digest=request.logical_input_digest,
            formatted_input_digest=request.logical_input_digest,
            formatted_input_token_count=self.count_tokens(request.logical_input),
            loaded_context_limit=self.config.context_tokens,
        )

    def check_readiness(self) -> ModelRuntimeStatus:
        return ModelRuntimeStatus(
            adapter="fixture",
            endpoint=self.config.endpoint,
            model=self.config.model,
            reachable=True,
            model_available=True,
            model_state="available",
            idle_slots=None,
            total_slots=None,
            ready=True,
            configured_context_limit=self.config.context_tokens,
            loaded_context_limit=self.config.context_tokens,
            effective_context_limit=self.config.context_tokens,
        )

    def close(self) -> None:
        return None

    def run_model_task(self, task: ModelTaskRequest) -> ModelTaskResponse:
        if task.execution_spec.schema_id == "paragraph_hypothesis_text_v1":
            raw_output = b"abstain: fixture_no_claim\n"
        elif (
            task.execution_spec.schema_id == "hybrid_mention_occurrence_selection_text_v1"
            and task.task_type == "hybrid_mention_proposal"
        ):
            raw_output = b"abstain: fixture_no_mentions\n"
        elif (
            task.execution_spec.schema_id == HYBRID_MENTION_INTERPRETATION_SCHEMA_ID
            and task.task_type == "hybrid_mention_interpretation"
        ):
            support_label = next(
                line.removeprefix("candidate_source: ")
                for line in task.rendered_input.decode().splitlines()
                if line.startswith("candidate_source: ")
            )
            raw_output = (
                "referentiality: anaphoric\n"
                "contextual_kind: unclear\n"
                "discourse_role: other\n"
                f"support: {support_label}\n"
            ).encode()
        elif task.execution_spec.schema_id == "event_head_judgment_text_v2":
            raw_output = b"N"
        elif task.execution_spec.schema_id == "event_verb_role_text_v1":
            raw_output = b"S"
        elif task.execution_spec.schema_id == "event_binary_semantic_text_v1":
            raw_output = b"N"
        elif task.execution_spec.schema_id == STANDING_FACT_SCHEMA_ID:
            raw_output = b"abstain: fixture_no_standing_fact\n"
        elif task.execution_spec.schema_id == "constituent_selection_label_v1":
            raw_output = b"NONE"
        elif task.execution_spec.schema_id == "semantic_reference_challenge_text_v2":
            raw_output = b"antecedent: unresolved\nreason: fixture_reference_unresolved\n"
        elif task.execution_spec.schema_id == "semantic_reference_candidate_validation_text_v1":
            raw_output = b"verdict: unclear\nreason: fixture_reference_unclear\n"
        else:
            raw_output = b"outcome: abstain\nreason: fixture_no_claim\n"
        return ModelTaskResponse(
            raw_output=raw_output,
            execution_receipt=ModelExecutionReceipt(
                model_identity_digest=model_identity_snapshot_digest(self.configured_identity),
                generation_parameters_digest=generation_parameters_digest(
                    task.execution_spec.generation_parameters
                ),
                rendered_input_digest=hashlib.sha256(task.rendered_input).hexdigest(),
                input_token_count=task.input_admission.formatted_input_token_count,
                output_token_count=None,
            ),
        )


def generation_parameters(config: ModelExecutionConfig) -> tuple[ExecutionSetting, ...]:
    maximum = ExecutionSetting("max_output_tokens", config.max_output_tokens)
    if config.adapter == "openai":
        return (maximum, ExecutionSetting("reasoning_effort", "none"))
    return (maximum, ExecutionSetting("seed", 17), ExecutionSetting("temperature", 0))


def short_answer_limit(config: ModelExecutionConfig) -> int:
    return (
        OPENAI_SHORT_ANSWER_LIMIT
        if config.adapter == "openai"
        else BOUNDED_ANSWER_MAX_OUTPUT_TOKENS
    )


def build_model_runtime_readiness(config: ModelExecutionConfig) -> ModelRuntimeReadiness:
    if config.adapter == "fixture":
        raise ValueError(
            "model status requires lm_studio, openai, llama_server, or ollama runtime."
        )
    if config.adapter in {"lm_studio", "openai"}:
        return build_model_task_runtime(config)
    if config.adapter == "llama_server":
        return _llama_server_runtime(config)
    if config.adapter == "ollama":
        return OllamaModelRuntime(
            endpoint=config.endpoint,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
            context_tokens=config.context_tokens,
            max_output_tokens=config.max_output_tokens,
        )
    raise ValueError(f"Unsupported model runtime: {config.adapter}")


def build_model_task_runtime(config: ModelExecutionConfig) -> ExecutableModelRuntime:
    """Build the configured runtime only when it can execute staged model tasks."""
    if config.adapter in {"lm_studio", "openai"}:
        runtime = OpenAIModelRuntime if config.adapter == "openai" else LMStudioModelRuntime
        return runtime(
            endpoint=config.endpoint,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
            context_tokens=config.context_tokens,
            max_output_tokens=config.max_output_tokens,
        )
    if config.adapter == "llama_server" and config.llama_server_native is not None:
        return _llama_server_runtime(config)
    if config.adapter == "fixture":
        return FixtureModelTaskRuntime(config)
    raise ValueError(f"Automatic extraction requires a task runtime: {config.adapter}")


def _llama_server_runtime(config: ModelExecutionConfig) -> LlamaServerModelRuntime:
    return LlamaServerModelRuntime(
        endpoint=config.endpoint,
        model=config.model,
        timeout_seconds=config.timeout_seconds,
        context_tokens=config.context_tokens,
        max_output_tokens=config.max_output_tokens,
        native=config.llama_server_native,
    )
