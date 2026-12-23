from __future__ import annotations

import hashlib
import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Event, Thread
from typing import cast

import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_adapters.llama_server_model_runtime import LlamaServerModelRuntime
from kotekomi_application import (
    AnalysisUnitPlanningInput,
    BoundedExtractionInput,
    ContextManifestInput,
    ContextModelProfile,
    ExecutionSetting,
    ModelRuntimeDeadlineExceeded,
    ModelRuntimeResponseError,
    ModelTaskRequest,
    Uuid4ModelRunIdFactory,
    build_context_manifest,
    plan_analysis_units,
    run_bounded_extraction,
)
from kotekomi_application.model_run_timing import UtcModelRunClock
from kotekomi_application.source_grounded_proposition_preview import (
    PropositionFragmentTaskSchemaRegistry,
)
from kotekomi_application.staged_model_extraction import (
    ModelExecutionSpec,
    ModelInputAdmissionRequest,
    admit_model_input,
)
from kotekomi_domain import ModelInputAdmissionStatus, ModelRunStatus
from kotekomi_pipelines.cli import main
from kotekomi_pipelines.config import load_config
from kotekomi_pipelines.model_runtime import (
    ExecutableModelRuntime,
    build_model_task_runtime,
    generation_parameters,
)

TEMPLATE = "test template"
FORMATTED = "<turn>user\nA synthetic note.<turn>end"
ALIAS = "local-synthetic"
BUILD = "synthetic-build"


@dataclass
class NativeHarness:
    runtime: ExecutableModelRuntime
    config_path: Path
    props: dict[str, object]
    tokens: list[int]
    paths: list[str]
    completions: list[dict[str, object]]
    prompt_tokens: int = 7424
    computed_prompt_tokens: int | None = None
    cached_prompt_tokens: int = 0
    truncated: bool = False
    weights_path: Path | None = None
    provider_error: str | None = None
    pause_response: Event | None = None
    predicted_tokens: int = 3
    completion_content: str = "fixture answer"
    logical_inputs: list[str] = field(default_factory=list[str])

    def task(self, output_cap: int = 512) -> ModelTaskRequest:
        logical = b"A synthetic note."
        identity = self.runtime.configured_identity
        admission = admit_model_input(
            ModelInputAdmissionRequest(
                model_run_id="mrn_case",
                extraction_task_id="ext_case",
                model_profile_id="native-test",
                model_identity=identity,
                logical_input=logical,
                configured_context_limit=8192,
                reserved_output_tokens=512,
                safety_margin_tokens=256,
            ),
            self.runtime,
        )
        digest = hashlib.sha256(logical).hexdigest()
        spec = ModelExecutionSpec(
            model_profile_id="native-test",
            model_identity=identity,
            generation_parameters=(
                ExecutionSetting("max_output_tokens", output_cap),
                ExecutionSetting("seed", 42),
                ExecutionSetting("temperature", 0),
            ),
            prompt_id="test",
            prompt_digest=digest,
            schema_id="test",
            schema_digest=digest,
            context_manifest_id="ctx_test",
            context_manifest_digest=digest,
            rendered_input_digest=digest,
            output_contract_version="v1",
        )
        return ModelTaskRequest(
            extraction_task_id="ext_case",
            task_fingerprint=digest,
            task_type="synthetic",
            context_manifest_id=spec.context_manifest_id,
            context_manifest_digest=digest,
            rendered_input=logical,
            rendered_input_digest=digest,
            execution_spec=spec,
            input_admission=admission,
        )


@pytest.fixture
def native(tmp_path: Path) -> Iterator[NativeHarness]:
    weight = tmp_path / "invented.gguf"
    weight.write_bytes(b"synthetic fixture weights")
    props: dict[str, object] = {
        "model_alias": ALIAS,
        "model_path": str(weight),
        "build_info": BUILD,
        "chat_template": TEMPLATE,
        "bos_token": "<bos>",
        "eos_token": "<eos>",
        "total_slots": 1,
        "default_generation_settings": {"n_ctx": 8192},
    }
    tokens = [100 + index % 131 for index in range(7424)]
    paths: list[str] = []
    completions: list[dict[str, object]] = []
    harness: NativeHarness

    class Endpoint(BaseHTTPRequestHandler):
        def do_GET(self) -> None:
            paths.append(self.path)
            if self.path == "/props":
                self.reply(props)
            elif self.path == "/slots":
                self.reply([{"is_processing": False}])
            else:
                raise AssertionError(self.path)

        def do_POST(self) -> None:
            paths.append(self.path)
            payload = cast(
                dict[str, object],
                json.loads(self.rfile.read(int(self.headers["Content-Length"]))),
            )
            if self.path == "/apply-template":
                messages = cast(list[dict[str, str]], payload["messages"])
                (message,) = messages
                logical = message["content"]
                harness.logical_inputs.append(logical)
                assert payload == {
                    "messages": [{"role": "user", "content": logical}],
                    "add_generation_prompt": True,
                    "chat_template_kwargs": {"enable_thinking": False},
                }
                self.reply({"prompt": FORMATTED})
            elif self.path == "/tokenize":
                assert payload == {
                    "content": FORMATTED,
                    "parse_special": True,
                    "add_special": False,
                }
                self.reply({"tokens": tokens})
            elif self.path == "/completion":
                completions.append(payload)
                if harness.pause_response is not None:
                    harness.pause_response.wait(timeout=10)
                    return
                if harness.provider_error is not None:
                    self.reply({"error": harness.provider_error}, status=422)
                    return
                self.reply(
                    {
                        "model": ALIAS,
                        "content": harness.completion_content,
                        "tokens_evaluated": harness.prompt_tokens,
                        "tokens_predicted": harness.predicted_tokens,
                        "truncated": harness.truncated,
                        "stop": True,
                        "stop_type": "eos",
                        "timings": {
                            "prompt_n": (
                                harness.prompt_tokens
                                if harness.computed_prompt_tokens is None
                                else harness.computed_prompt_tokens
                            ),
                            "cache_n": harness.cached_prompt_tokens,
                        },
                        "generation_settings": {
                            "n_predict": payload["n_predict"],
                            "seed": payload["seed"],
                            "temperature": 0,
                        },
                    }
                )
            else:
                raise AssertionError(self.path)

        def reply(self, value: object, *, status: int = 200) -> None:
            raw = json.dumps(value).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever)
        thread.start()
        try:
            config_path = tmp_path / "kotekomi.toml"
            config_path.write_text(
                'runtime_profile = "native-test"\n'
                'ledger_path = "kotekomi.db"\n'
                'archive_path = "archive"\n'
                '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
                f"[runtime_profiles.native-test]\n"
                f'adapter = "llama_server"\n'
                f'endpoint = "http://127.0.0.1:{server.server_port}"\n'
                f'model = "{ALIAS}"\n'
                "timeout_seconds = 5\n"
                "context_tokens = 8192\n"
                "max_output_tokens = 512\n"
                "[runtime_profiles.native-test.llama_server_native]\n"
                'weights_path = "invented.gguf"\n'
                f'weights_sha256 = "{hashlib.sha256(weight.read_bytes()).hexdigest()}"\n'
                f'template_sha256 = "{hashlib.sha256(TEMPLATE.encode()).hexdigest()}"\n'
                f'build_info = "{BUILD}"\n',
                encoding="utf-8",
            )
            config = load_config(
                config_path=config_path, ledger_path_override=None, archive_path_override=None
            )
            runtime = build_model_task_runtime(config.model_execution)
            harness = NativeHarness(
                runtime, config_path, props, tokens, paths, completions, weights_path=weight
            )
            yield harness
        finally:
            server.shutdown()
            thread.join()


def test_native_runtime_factory_sends_the_exact_admitted_token_array(native: NativeHarness) -> None:
    status = native.runtime.check_readiness()
    assert status.ready and status.loaded_context_limit == status.effective_context_limit == 8192
    native.paths.clear()
    task = native.task()
    assert task.input_admission.required_capacity == 8192
    vector = json.dumps(native.tokens, separators=(",", ":")).encode()
    assert task.input_admission.formatted_input_digest == hashlib.sha256(vector).hexdigest()
    assert task.input_admission.status is ModelInputAdmissionStatus.READY
    result = native.runtime.run_model_task(task)
    assert result.raw_output == b"fixture answer"
    assert result.execution_receipt.input_token_count == len(native.tokens)
    assert result.execution_receipt.output_token_count == 3
    assert native.paths == ["/props", "/apply-template", "/tokenize", "/props", "/completion"]
    assert native.logical_inputs == ["A synthetic note."]
    assert native.completions == [
        {
            "prompt": native.tokens,
            "n_predict": 512,
            "seed": 42,
            "temperature": 0,
            "stream": False,
            "cache_prompt": False,
            "id_slot": 0,
        }
    ]


def test_native_runtime_blocks_the_one_token_overflow_without_sending(
    native: NativeHarness,
) -> None:
    native.tokens.append(55)
    task = native.task()
    assert task.input_admission.required_capacity == 8193
    assert task.input_admission.status is ModelInputAdmissionStatus.CONTEXT_BUDGET_BLOCKED
    with pytest.raises(ModelRuntimeResponseError, match="admission is not ready"):
        native.runtime.run_model_task(task)
    assert native.paths == ["/props", "/apply-template", "/tokenize"]
    assert native.completions == []


@pytest.mark.parametrize(
    ("key", "changed"),
    [
        ("chat_template", "different template"),
        ("model_alias", "other model"),
        ("default_generation_settings", {"n_ctx": 4096}),
        ("bos_token", "<other_bos>"),
        ("build_info", "changed tokenizer implementation"),
    ],
)
def test_native_runtime_rejects_identity_drift_before_completion(
    native: NativeHarness, key: str, changed: object
) -> None:
    task = native.task()
    native.props[key] = changed
    with pytest.raises(ModelRuntimeResponseError):
        native.runtime.run_model_task(task)
    assert native.completions == []


def test_native_runtime_rejects_mismatched_runtime_prompt_usage(native: NativeHarness) -> None:
    task = native.task()
    native.prompt_tokens -= 1
    with pytest.raises(ModelRuntimeResponseError, match="prompt token count"):
        native.runtime.run_model_task(task)
    with pytest.raises(ModelRuntimeResponseError, match="differs from its admission"):
        native.runtime.run_model_task(task)
    assert len(native.completions) == 1


def test_native_runtime_preserves_full_input_count_when_backend_reports_cache(
    native: NativeHarness,
) -> None:
    task = native.task()
    native.computed_prompt_tokens = 424
    native.cached_prompt_tokens = 7000
    response = native.runtime.run_model_task(task)
    assert response.execution_receipt.input_token_count == 7424
    assert native.completions[0]["cache_prompt"] is False
    assert len(cast(list[int], native.completions[0]["prompt"])) == 7424


def test_native_runtime_rejects_truncation_even_with_matching_full_prompt_count(
    native: NativeHarness,
) -> None:
    task = native.task()
    native.computed_prompt_tokens = 424
    native.cached_prompt_tokens = 7000
    native.truncated = True
    with pytest.raises(ModelRuntimeResponseError, match="untruncated EOS"):
        native.runtime.run_model_task(task)
    assert len(native.completions) == 1


def test_native_runtime_holds_when_local_artifact_changes(native: NativeHarness) -> None:
    task = native.task()
    assert native.weights_path is not None
    native.weights_path.write_bytes(b"changed")
    with pytest.raises(ModelRuntimeResponseError, match="weights"):
        native.runtime.run_model_task(task)
    assert native.completions == []


def test_provider_error_body_is_not_part_of_persistable_failure(native: NativeHarness) -> None:
    native.provider_error = "SYNTHETIC_UNTRUSTED_PROVIDER_MARKER"
    task = native.task()
    with pytest.raises(ModelRuntimeResponseError, match=r"/completion HTTP 422") as error:
        native.runtime.run_model_task(task)
    assert native.provider_error not in str(error.value)
    assert error.value.safe_failure_message == str(error.value)
    assert len(native.completions) == 1


def test_native_runtime_sends_the_two_token_task_cap_with_the_admitted_order(
    native: NativeHarness,
) -> None:
    native.predicted_tokens = 2
    task = native.task(output_cap=2)
    result = native.runtime.run_model_task(task)
    assert task.input_admission.reserved_output_tokens == 512
    assert native.completions[0]["n_predict"] == 2
    assert native.completions[0]["prompt"] == native.tokens
    assert result.execution_receipt.output_token_count == 2


def test_ambiguous_native_timeout_cannot_reuse_admission_or_send_twice(
    native: NativeHarness,
) -> None:
    native.pause_response = Event()
    task = native.task(output_cap=2)
    runtime = cast(LlamaServerModelRuntime, native.runtime)
    runtime.timeout_seconds = 0.35
    try:
        with pytest.raises(ModelRuntimeDeadlineExceeded):
            runtime.run_model_task(task)
        with pytest.raises(ModelRuntimeResponseError, match="differs from its admission"):
            runtime.run_model_task(task)
        assert len(native.completions) == 1
    finally:
        native.pause_response.set()


@pytest.mark.parametrize(
    ("reply", "error_code", "message"),
    [
        ("success", None, None),
        ("timeout", "ModelRuntimeDeadlineExceeded", "wall-clock deadline"),
        ("output_cap", "ModelRuntimeResponseError", "output token count is out of bounds"),
        ("http_error", "ModelRuntimeResponseError", "/completion HTTP 422"),
    ],
)
def test_staged_native_completion_persists_one_terminal_run(
    native: NativeHarness,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    reply: str,
    error_code: str | None,
    message: str | None,
) -> None:
    class RollbackClock(UtcModelRunClock):
        def now(self) -> datetime:
            return next(wall_times)

    started = datetime(2026, 12, 23, 12, tzinfo=UTC)
    observed_completion = started - timedelta(hours=1)
    wall_times = iter((started, observed_completion))
    source = tmp_path / "note.txt"
    source.write_text("Mira opened the window.\n", encoding="utf-8")
    args = ["--config", str(native.config_path)]
    assert main([*args, "ledger", "init"]) == 0
    assert (
        main(
            [*args, "source", "add-file", str(source), "--source-url", "https://example.test/note"]
        )
        == 0
    )
    capsys.readouterr()
    config = load_config(
        config_path=native.config_path, ledger_path_override=None, archive_path_override=None
    )
    archive = LocalArchiveStore(config.archive_path)
    registry = PropositionFragmentTaskSchemaRegistry()
    schema = registry.resolve(registry.schema_id)
    prompt = b"Is 'opened' part of the proposition?"
    native.completion_content = " Y\n"
    native.predicted_tokens = 513 if reply == "output_cap" else 2
    private_body = "SYNTHETIC_UNTRUSTED_PROVIDER_MARKER"
    if reply == "http_error":
        native.provider_error = private_body
    if reply == "timeout":
        native.pause_response = Event()

    with sqlite_ledger_transaction(config.ledger_path, create=False) as ledger:
        (document,) = ledger.list_documents()
        (representation,) = ledger.list_document_representations()
        (unit,) = plan_analysis_units(
            AnalysisUnitPlanningInput(
                representation.id, "fixture", "proposition_fragment", focus_node_types=("document",)
            ),
            ledger,
        ).units
        manifest = build_context_manifest(
            ContextManifestInput(
                unit,
                ContextModelProfile("native-test", 8192, 512, 256),
                "test_fragment",
                prompt,
                schema.schema_id,
                schema.canonical_schema_bytes,
                "test_fragment_v1",
            ),
            ledger,
            native.runtime,
        ).manifest
        spec = ModelExecutionSpec(
            model_profile_id=manifest.model_profile_id,
            model_identity=native.runtime.configured_identity,
            generation_parameters=generation_parameters(config.model_execution),
            prompt_id=manifest.prompt_id,
            prompt_digest=manifest.prompt_digest,
            schema_id=manifest.schema_id,
            schema_digest=manifest.schema_digest,
            context_manifest_id=manifest.id,
            context_manifest_digest=manifest.manifest_digest,
            rendered_input_digest=manifest.rendered_input_digest,
            output_contract_version=schema.output_contract_version,
        )
        if reply == "timeout":
            cast(LlamaServerModelRuntime, native.runtime).timeout_seconds = 1.5
        try:
            outcome = run_bounded_extraction(
                BoundedExtractionInput(
                    document.source_id,
                    document.id,
                    representation.id,
                    manifest.id,
                    prompt,
                    spec,
                    "test_fragment_v1",
                    task_type="proposition_fragment",
                ),
                ledger,
                archive,
                native.runtime,
                Uuid4ModelRunIdFactory(),
                native.runtime,
                registry,
                clock=RollbackClock(),
            )
        finally:
            if native.pause_response is not None:
                native.pause_response.set()

    with sqlite_ledger_transaction(config.ledger_path, create=False) as ledger:
        (run,) = ledger.list_model_runs()
        assert run == outcome.model_run
        assert not ledger.list_proposed_changes()
    (sent,) = native.completions
    assert sent["prompt"] == native.tokens and sent["n_predict"] == 512
    assert native.logical_inputs[-1] == manifest.rendered_input.decode()
    assert run.runtime_invoked and run.input_admission is not None
    assert run.input_admission.required_capacity == 8192
    assert (
        run.execution_diagnostics["observed_wall_completed_at"] == observed_completion.isoformat()
    )
    elapsed = run.execution_diagnostics["elapsed_milliseconds"]
    assert type(elapsed) is int
    assert run.started_at == started and run.completed_at == started + timedelta(
        milliseconds=elapsed
    )
    archived_outputs = list((config.archive_path / "model-runs").glob("*.json"))
    if message is None:
        assert run.status is ModelRunStatus.SUCCEEDED
        assert run.execution_receipt is not None
        assert run.execution_receipt["rendered_input_digest"] == manifest.rendered_input_digest
        assert run.execution_receipt["input_token_count"] == 7424
        assert run.execution_receipt["output_token_count"] == 2
        assert run.raw_output_artifact_id == run.id and len(archived_outputs) == 1
        assert archive.read_model_run_output(run.id) == b" Y\n"
    else:
        assert run.status is ModelRunStatus.RUNTIME_FAILED and run.error_code == error_code
        assert run.error_message is not None and message in run.error_message
        assert private_body not in run.model_dump_json()
        assert run.execution_receipt is None and run.raw_output_artifact_id is None
        assert archived_outputs == []

    assert main([*args, "model", "runs", "--format", "json"]) == 0
    stdout, stderr = capsys.readouterr()
    (public_run,) = json.loads(stdout)["model_runs"]
    assert public_run["model_run_id"] == run.id and public_run["status"] == run.status.value
    assert public_run["elapsed_milliseconds"] == elapsed
    assert private_body not in stdout + stderr and "Mira opened" not in stdout + stderr
