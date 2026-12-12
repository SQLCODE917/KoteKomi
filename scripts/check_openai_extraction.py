"""One synthetic verb judgment through the staged Port. Never reads an operator config."""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

from kotekomi_application import (
    ModelExecutionSpec,
    ModelInputAdmissionRequest,
    ModelRuntimeError,
    ModelTaskRequest,
    ModelTaskRuntime,
    admit_model_input,
)
from kotekomi_application.hybrid_event_trigger_model_output import (
    EventVerbRoleAnswerValue,
    event_verb_role_answer_schema_bytes,
    parse_event_verb_role_answer,
)
from kotekomi_pipelines.config import ModelExecutionConfig, load_config
from kotekomi_pipelines.model_runtime import build_model_task_runtime, generation_parameters


def _digest(payload: bytes) -> str:
    return hashlib.sha256(payload).hexdigest()


def smoke_config() -> ModelExecutionConfig:
    with TemporaryDirectory() as directory:
        path = Path(directory) / "smoke.toml"
        path.write_text(
            'runtime_profile = "openai"\n[runtime_profiles.openai]\n'
            "max_output_tokens = 16\ntimeout_seconds = 30\n"
        )
        return load_config(
            config_path=path, ledger_path_override=None, archive_path_override=None
        ).model_execution


def synthetic_task(runtime: ModelTaskRuntime, config: ModelExecutionConfig) -> ModelTaskRequest:
    prompt = (Path(__file__).resolve().parents[1] / "prompts/event_verb_role_v1.md").read_bytes()
    rendered = prompt + (
        b'\n\n[task]\nSentence as a JSON string:\n"Mira opened the window."\n'
        b'Marked verb as a JSON string:\n"opened"\n'
        b'Text before the marked verb as a JSON string:\n"Mira "\n'
        b'Text after the marked verb as a JSON string:\n" the window."\n'
    )
    if len(rendered) > 2048:
        raise ValueError("Smoke prompt exceeds its byte limit.")
    spec = ModelExecutionSpec(
        model_profile_id="openai",
        model_identity=runtime.configured_identity,
        generation_parameters=generation_parameters(config),
        prompt_id="event_verb_role_v1",
        prompt_digest=_digest(prompt),
        schema_id="event_verb_role_text_v1",
        schema_digest=_digest(event_verb_role_answer_schema_bytes()),
        context_manifest_id="ctx_openai_smoke",
        context_manifest_digest=_digest(prompt),
        rendered_input_digest=_digest(rendered),
        output_contract_version="event_verb_role_text_v1",
    )
    admission = admit_model_input(
        ModelInputAdmissionRequest(
            model_run_id="mrn_openai_smoke",
            extraction_task_id="ext_openai_smoke",
            model_profile_id=spec.model_profile_id,
            model_identity=spec.model_identity,
            logical_input=rendered,
            configured_context_limit=config.context_tokens,
            reserved_output_tokens=config.max_output_tokens,
            safety_margin_tokens=256,
        ),
        runtime,
    )
    return ModelTaskRequest(
        extraction_task_id=admission.extraction_task_id,
        task_fingerprint=_digest(rendered),
        task_type="event_verb_role",
        context_manifest_id=spec.context_manifest_id,
        context_manifest_digest=spec.context_manifest_digest,
        rendered_input=rendered,
        rendered_input_digest=spec.rendered_input_digest,
        execution_spec=spec,
        input_admission=admission,
    )


def main() -> int:
    config = smoke_config()
    runtime = build_model_task_runtime(config)
    try:
        task = synthetic_task(runtime, config)
        if task.input_admission.formatted_input_token_count > 512:
            raise ValueError("Smoke prompt exceeds its token limit.")
        result = runtime.run_model_task(task)
    except ModelRuntimeError as error:
        print(str(error), file=sys.stderr)
        return 1
    receipt = result.execution_receipt
    print(
        f"model={config.model} input_tokens={receipt.input_token_count} "
        f"output_tokens={receipt.output_token_count}"
    )
    try:
        answer = parse_event_verb_role_answer(result.raw_output)
    except ValueError:
        print("Invalid verb role answer.", file=sys.stderr)
        return 1
    print(f"verb_role={answer.value.value}")
    return 0 if answer.value is EventVerbRoleAnswerValue.EVENT else 1


if __name__ == "__main__":
    raise SystemExit(main())
