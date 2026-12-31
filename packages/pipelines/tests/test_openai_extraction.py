"""Exercise the real profile, Port, admission and Adapter with an offline HTTP boundary."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from functools import partial
from pathlib import Path
from traceback import format_exception
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_adapters.openai_budget import OpenAIExperimentBudget
from kotekomi_adapters.openai_model_runtime import OPENAI_MODEL, OpenAIModelRuntime
from kotekomi_application import (
    ExecutionSetting,
    ModelRuntimeDeadlineExceeded,
    ModelRuntimeResponseError,
    ModelRuntimeUnavailableError,
    generation_parameters_digest,
)
from kotekomi_application.hybrid_document_orchestration import IngestionParagraphCheckpoint
from kotekomi_pipelines import cli, hybrid_document_ingestion, ingestion_workflow, model_runtime
from kotekomi_pipelines.config import PipelineConfig, load_config
from kotekomi_pipelines.hybrid_document_ingestion import (
    _FixtureMentionProposer,  # pyright: ignore[reportPrivateUsage]
    _policy_input,  # pyright: ignore[reportPrivateUsage]
    _RuntimeResources,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_pipelines.model_runtime import (
    build_model_runtime_readiness,
    build_model_task_runtime,
    generation_parameters,
    short_answer_limit,
)

from packages.adapters.tests.fixtures.pdf.generate_project_fixtures import (
    _serialize_pdf,  # pyright: ignore[reportPrivateUsage]
    _stream,  # pyright: ignore[reportPrivateUsage]
)
from scripts.check_openai_extraction import main, smoke_config, synthetic_task
from scripts.evaluate_release import main as release_main


def _completed() -> dict[str, object]:
    return {
        "object": "response",
        "model": OPENAI_MODEL,
        "status": "completed",
        "output": [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": "E"}],
            }
        ],
        "usage": {"input_tokens": 101, "output_tokens": 1},
    }


@pytest.fixture
def requests(monkeypatch: pytest.MonkeyPatch) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    async def respond(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        seen.append(request)
        assert request.url.host == "api.openai.com" and request.url.scheme == "https"
        assert request.headers["authorization"] == "Bearer test-only"
        if request.url.path == "/v1/models/" + OPENAI_MODEL:
            assert request.method == "GET"
            return httpx.Response(200, json={"object": "model", "id": OPENAI_MODEL})
        assert request.method == "POST"
        if request.url.path == "/v1/responses/input_tokens":
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        assert request.url.path == "/v1/responses"
        return httpx.Response(200, json=_completed())

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", respond)
    return seen


def test_single_profile_switch(tmp_path: Path, requests: list[httpx.Request]) -> None:
    path = tmp_path / "kotekomi.toml"

    def read(profile: str):
        path.write_text(f'runtime_profile = "{profile}"\n')
        return load_config(config_path=path, ledger_path_override=None, archive_path_override=None)

    local = read("lm-studio")
    cloud = read("openai")
    assert local == replace(cloud, model_execution=local.model_execution)
    assert local.model_execution.adapter == "lm_studio"
    assert short_answer_limit(local.model_execution) == 2
    assert ExecutionSetting("seed", 17) in generation_parameters(local.model_execution)
    assert cloud.model_execution.adapter == "openai"
    assert short_answer_limit(cloud.model_execution) == 16
    assert read("lm-studio") == local
    assert not requests
    status = build_model_runtime_readiness(cloud.model_execution).check_readiness()
    assert status.ready and status.effective_context_limit == 16384
    assert len(requests) == 1


def test_smoke_uses_real_factory_and_reports_only_usage_and_answer(
    requests: list[httpx.Request], capsys: pytest.CaptureFixture[str]
) -> None:
    assert main() == 0
    assert len(requests) == 2
    count, completion = (json.loads(r.content) for r in requests)
    assert count == {"model": OPENAI_MODEL, "input": completion["input"]}
    assert "Mira opened the window." in count["input"]
    assert completion == {
        **count,
        "store": False,
        "reasoning": {"effort": "none"},
        "max_output_tokens": 16,
    }
    assert capsys.readouterr().out == (
        f"model={OPENAI_MODEL} input_tokens=101 output_tokens=1\nverb_role=EVENT\n"
    )


def test_usage_and_admission_have_distinct_counts(requests: list[httpx.Request]) -> None:
    config = smoke_config()
    runtime = build_model_task_runtime(config)
    task = synthetic_task(runtime, config)
    assert task.input_admission.formatted_input_token_count == 100
    result = runtime.run_model_task(task)
    assert result.raw_output == b"E"
    receipt = result.execution_receipt
    assert receipt.input_token_count == 101
    assert receipt.rendered_input_digest == task.rendered_input_digest
    assert receipt.generation_parameters_digest == generation_parameters_digest(
        task.execution_spec.generation_parameters
    )
    assert len(requests) == 2


def test_rejects_blocked_input_drift_and_unknown_settings(requests: list[httpx.Request]) -> None:
    cfg = smoke_config()
    runtime = build_model_task_runtime(cfg)
    task = synthetic_task(runtime, cfg)
    with pytest.raises(ModelRuntimeResponseError, match="ready admission"):
        runtime.run_model_task(replace(task, rendered_input=b"different"))
    settings = task.execution_spec.generation_parameters + (ExecutionSetting("seed", 17),)
    with pytest.raises(ModelRuntimeResponseError, match="generation settings"):
        runtime.run_model_task(
            replace(
                task, execution_spec=replace(task.execution_spec, generation_parameters=settings)
            )
        )
    cfg = replace(cfg, context_tokens=300)
    runtime = build_model_task_runtime(cfg)
    blocked = synthetic_task(runtime, cfg)
    assert blocked.input_admission.status.value == "context_budget_blocked"
    with pytest.raises(ModelRuntimeResponseError, match="ready admission"):
        runtime.run_model_task(blocked)
    assert all(r.url.path.endswith("/input_tokens") for r in requests)


def test_no_key_or_untrusted_endpoint_never_sends(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = smoke_config()
    with pytest.raises(ValueError, match="official HTTPS"):
        build_model_task_runtime(replace(cfg, endpoint="https://example.org/v1"))
    monkeypatch.delenv("OPENAI_API_KEY")
    runtime = build_model_task_runtime(cfg)
    assert not runtime.check_readiness().ready
    with pytest.raises(ModelRuntimeUnavailableError, match="OPENAI_API_KEY"):
        synthetic_task(runtime, cfg)
    assert not requests


@pytest.mark.parametrize(
    ("failure", "message"),
    [
        ("model", "OpenAI response violated model or token limits during generation."),
        ("status", "Invalid or incomplete OpenAI response during generation."),
        ("output", "Invalid or incomplete OpenAI response during generation."),
        ("usage", "Invalid or incomplete OpenAI response during generation."),
        ("redirect", "OpenAI returned an unexpected HTTP status during generation."),
        ("rate", "OpenAI returned HTTP 429 during generation (unknown)."),
        ("timeout", "OpenAI request exceeded its deadline during generation."),
        ("transport-timeout", "OpenAI request timed out during generation."),
        ("connection", "OpenAI connection failed during generation."),
        ("other", "OpenAI request failed during generation."),
    ],
)
def test_no_retry_or_unsafe_provider_diagnostics(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch, failure: str, message: str
) -> None:
    cfg = smoke_config()
    runtime = build_model_task_runtime(cfg)
    task = synthetic_task(runtime, cfg)

    async def fail(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure == "timeout":
            raise TimeoutError("test-only")
        if failure == "transport-timeout":
            raise httpx.ReadTimeout("test-only", request=request)
        if failure == "connection":
            raise httpx.ConnectError("test-only", request=request)
        if failure == "other":
            raise httpx.HTTPError("test-only")
        if failure in {"rate", "redirect"}:
            return httpx.Response(
                429 if failure == "rate" else 307,
                text="test-only",
                headers={"location": "https://example.org/"},
            )
        return httpx.Response(200, json={**_completed(), failure: "test-only"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    if failure == "timeout":
        error = ModelRuntimeDeadlineExceeded
    elif failure in {"transport-timeout", "connection", "other"}:
        error = ModelRuntimeUnavailableError
    else:
        error = ModelRuntimeResponseError
    with pytest.raises(error) as raised:
        runtime.run_model_task(task)
    assert str(raised.value) == message
    assert "test-only" not in "".join(format_exception(raised.value))
    assert len(requests) == 2


def test_shared_experiment_budget_blocks_second_request_before_generation(
    requests: list[httpx.Request],
) -> None:
    config = smoke_config()
    # Reserve the whole configured input window even when the count endpoint differs.
    maximum = config.context_tokens * 75 + config.max_output_tokens * 450
    budget = OpenAIExperimentBudget(limit=maximum)
    runtime = OpenAIModelRuntime(
        endpoint=config.endpoint,
        model=config.model,
        timeout_seconds=config.timeout_seconds,
        context_tokens=config.context_tokens,
        max_output_tokens=config.max_output_tokens,
        budget=budget,
    )
    task = synthetic_task(runtime, config)
    runtime.run_model_task(task)
    assert budget.committed == 101 * 75 + 450
    with pytest.raises(ModelRuntimeResponseError, match="stopped"):
        runtime.run_model_task(task)
    assert budget.stopped and budget.completed == 1 and not budget.reserved
    assert len(requests) == 2


@pytest.mark.parametrize(
    ("phase", "http_status", "category", "message"),
    [
        ("readiness", 401, "http_401", "OpenAI returned HTTP 401 during readiness."),
        ("readiness", 403, "http_403", "OpenAI returned HTTP 403 during readiness."),
        ("readiness", 404, "http_404", "OpenAI returned HTTP 404 during readiness."),
        ("token counting", 401, "http_401", "OpenAI returned HTTP 401 during token counting."),
        (
            "token counting",
            200,
            "invalid_response",
            "Invalid or incomplete OpenAI response during token counting.",
        ),
        (
            "generation",
            200,
            "invalid_response",
            "Invalid or incomplete OpenAI response during generation.",
        ),
        ("generation", 200, None, None),
    ],
    ids=(
        "readiness-401",
        "readiness-403",
        "readiness-404",
        "count-401",
        "count-invalid",
        "generation-invalid",
        "generation-complete",
    ),
)
def test_evaluator_handoff_preserves_provider_phase_and_reservation(
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    phase: str,
    http_status: int,
    category: str | None,
    message: str | None,
) -> None:
    config = smoke_config()
    routes: list[str] = []
    count_route = "/v1/responses/input_tokens"
    maximum = config.context_tokens * 75 + config.max_output_tokens * 450

    def respond(request: httpx.Request) -> httpx.Response:
        routes.append(request.url.path)
        if request.url.path == count_route and phase == "generation":
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        if category is None:
            return httpx.Response(200, json=_completed())
        return httpx.Response(
            http_status, json={"status": "incomplete", "message": "test-only-body"}
        )

    def exercise(_root: Path, _models: Path, budget: OpenAIExperimentBudget) -> None:
        runtime = OpenAIModelRuntime(
            endpoint=config.endpoint,
            model=config.model,
            timeout_seconds=config.timeout_seconds,
            context_tokens=config.context_tokens,
            max_output_tokens=config.max_output_tokens,
            budget=budget,
            transport=httpx.MockTransport(respond),
        )
        if phase == "readiness":
            status = runtime.check_readiness()
            assert status.reachable and not status.ready and status.error_message == message
        elif category is None:
            assert runtime.run_model_task(synthetic_task(runtime, config)).raw_output == b"E"
            return
        else:
            with pytest.raises(ModelRuntimeResponseError) as raised:
                runtime.run_model_task(synthetic_task(runtime, config))
            assert str(raised.value) == message
        assert budget.stopped and budget.failure == message
        with pytest.raises(ModelRuntimeResponseError, match="stopped"):
            runtime.count_tokens(b"different")
        raise RuntimeError("Mock evaluation failed.")

    monkeypatch.setenv("OPENAI_API_KEY", "test-only-key")
    monkeypatch.setenv("PRIOR_COST_UNITS", "80857725")
    monkeypatch.setenv("RELEASE_MODELS", ".")
    monkeypatch.setattr("scripts.evaluate_release.evaluate", exercise)

    if category is None:
        release_main()
    else:
        with pytest.raises(RuntimeError, match="Mock evaluation failed"):
            release_main()

    captured = capsys.readouterr().out
    evidence = json.loads(captured.splitlines()[-1])
    assert evidence["record"] == "paid_smoke_evidence"
    assert evidence["status"] == ("complete" if category is None else "provider_failed")
    assert evidence["admission_reason"] is None
    assert evidence["provider_phase"] == (None if category is None else phase)
    assert evidence["provider_category"] == category
    assert (evidence["completed"], evidence["inputs"], evidence["outputs"]) == (
        (1, 101, 1) if category is None else (0, 0, 0)
    )
    outstanding = maximum / 100_000_000 if phase == "generation" and category is not None else 0
    committed = (101 * 75 + 450) if category is None else maximum if outstanding else 0
    assert evidence["outstanding"] == outstanding
    assert evidence["usd_bound"] == committed / 100_000_000
    assert evidence["prior_usd_bound"] == 0.80857725
    assert evidence["total_usd_bound"] == (80_857_725 + committed) / 100_000_000
    assert evidence["actual_billed_usd"] is None
    assert "test-only" not in captured
    assert (
        routes
        == {
            "readiness": ["/v1/models/" + OPENAI_MODEL],
            "token counting": [count_route],
            "generation": [count_route, "/v1/responses"],
        }[phase]
    )


@pytest.mark.parametrize(
    ("prior_input", "prior_bound", "reason"),
    [
        ("100000000", 1.0, "exhausted_budget"),
        ("250000000", 2.5, "exhausted_budget"),
        ("-1", None, "invalid_prior_bound"),
        ("1_000", None, "invalid_prior_bound"),
        ("sensitive-prior-value", None, "invalid_prior_bound"),
        ("9" * 400, None, "invalid_prior_bound"),
        (None, None, "invalid_prior_bound"),
        ("80857725", 0.80857725, "missing_key"),
    ],
    ids=(
        "at-cap",
        "historical",
        "negative",
        "nondecimal",
        "redacted",
        "overflow",
        "absent",
        "no-key",
    ),
)
def test_evaluator_handoff_refuses_before_first_provider_request(
    requests: list[httpx.Request],
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    prior_input: str | None,
    prior_bound: float | None,
    reason: str,
) -> None:
    if prior_input is None:
        monkeypatch.delenv("PRIOR_COST_UNITS", raising=False)
    else:
        monkeypatch.setenv("PRIOR_COST_UNITS", prior_input)
    if reason == "missing_key":
        monkeypatch.delenv("OPENAI_API_KEY")
    monkeypatch.setenv("GITHUB_SHA", "a" * 40)
    monkeypatch.setenv("RELEASE_MODELS", "/private-test-model-path")

    with pytest.raises(SystemExit) as raised:
        release_main()

    assert not requests
    captured = capsys.readouterr()
    assert not captured.err
    evidence = json.loads(captured.out)
    expected_sha = subprocess.check_output(("git", "rev-parse", "HEAD"), text=True, env={}).strip()
    assert evidence["record"] == "paid_smoke_evidence"
    assert evidence["status"] == "admission_denied"
    assert evidence["admission_reason"] == reason
    assert evidence["tested_sha"] == expected_sha
    assert evidence["provider_phase"] is None and evidence["provider_category"] is None
    assert evidence["completed"] == evidence["inputs"] == evidence["outputs"] == 0
    assert evidence["outstanding"] == evidence["usd_bound"] == 0
    assert evidence["stopped"] is True
    assert evidence["prior_usd_bound"] == evidence["total_usd_bound"] == prior_bound
    assert evidence["actual_billed_usd"] is None
    for marker in ("test-only", "sensitive-prior-value", "/private-test-model-path"):
        assert marker not in captured.out and marker not in str(raised.value)


def test_ingest_saves_provider_failure_after_the_budget_stops(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config_path = tmp_path / "ingest.toml"
    ledger_path = tmp_path / "ledger.db"
    archive_path = tmp_path / "archive"
    config_path.write_text(
        f'ledger_path = "{ledger_path}"\narchive_path = "{archive_path}"\n'
        'runtime_profile = "openai"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )
    source = tmp_path / "synthetic.pdf"
    source.write_bytes(
        _serialize_pdf(
            (
                b"<< /Type /Catalog /Pages 2 0 R >>",
                b"<< /Type /Pages /Kids [3 0 R 4 0 R] /Count 2 >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources 5 0 R /Contents 6 0 R >>",
                b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                b"/Resources 5 0 R /Contents 7 0 R >>",
                b"<< /Font << /F1 << /Type /Font /Subtype /Type1 /BaseFont /Helvetica >> >> >>",
                _stream(b"BT /F1 12 Tf 70 720 Td (Clear skies make the morning bright.) Tj ET"),
                _stream(b"BT /F1 12 Tf 70 720 Td (Rain arrives. The afternoon stays cool.) Tj ET"),
            )
        )
    )
    budget = OpenAIExperimentBudget()
    reservation_at_failure: list[int] = []
    checkpoints_before_failure: tuple[IngestionParagraphCheckpoint, ...] = ()
    routes: list[str] = []

    def local_resources(
        config: PipelineConfig, runtime: model_runtime.ExecutableModelRuntime
    ) -> _RuntimeResources:
        return _RuntimeResources(
            replace(config, model_execution=replace(config.model_execution, adapter="fixture")),
            runtime,
        )

    def respond(request: httpx.Request) -> httpx.Response:
        nonlocal checkpoints_before_failure
        route = request.url.path
        routes.append(route)
        assert not reservation_at_failure, "The stopped experiment sent another HTTP request."
        payload = json.loads(request.content)
        if route == "/v1/responses/input_tokens":
            return httpx.Response(
                200, json={"object": "response.input_tokens", "input_tokens": 100}
            )
        assert route == "/v1/responses"
        task = payload["input"]
        if "Rain arrives." in task:
            assert "occurrence" in task
            reservation_at_failure.append(budget.reserved)
            with sqlite_ledger_transaction(ledger_path, create=False) as repository:
                (running,) = repository.list_ingestion_runs()
                checkpoints_before_failure = repository.list_ingestion_paragraph_checkpoints(
                    running.id
                )
            return httpx.Response(503, text="private-provider-body")
        answer = "N" if "Return exactly one character: E or N." in task else "abstain: fixture"
        response = _completed()
        response["output"] = [
            {
                "type": "message",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": answer}],
            }
        ]
        return httpx.Response(200, json=response)

    monkeypatch.setenv("OPENAI_API_KEY", "test-only")
    monkeypatch.setattr(
        model_runtime,
        "OpenAIModelRuntime",
        partial(OpenAIModelRuntime, budget=budget, transport=httpx.MockTransport(respond)),
    )
    monkeypatch.setattr(hybrid_document_ingestion, "_RuntimeResources", local_resources)

    def fixture_policy(*args: Any, **kwargs: Any) -> Any:
        return replace(
            _policy_input(*args, **kwargs),
            mention_proposer_identity=_FixtureMentionProposer.policy_identity(),
        )

    monkeypatch.setattr(hybrid_document_ingestion, "_policy_input", fixture_policy)

    def ready(_config: PipelineConfig) -> SimpleNamespace:
        return SimpleNamespace(ready=True)

    monkeypatch.setattr(ingestion_workflow, "inspect_configured_model_resources", ready)

    base = ["--config", str(config_path)]
    assert cli.main([*base, "ingest", str(source), "--url", "https://example.test/synthetic"]) == 1
    output = capsys.readouterr()
    assert "OpenAI returned HTTP 503 during generation." in output.err
    assert "private-provider-body" not in output.err
    assert budget.stopped and budget.reserved > 0
    assert reservation_at_failure == [budget.reserved]
    assert budget.provider_failure is not None
    assert (budget.provider_failure.phase, budget.provider_failure.category) == (
        "generation",
        "http_503",
    )
    assert routes[-1] == "/v1/responses"

    archive = LocalArchiveStore(archive_path)
    with sqlite_ledger_transaction(ledger_path, create=False) as repository:
        (run,) = repository.list_ingestion_runs()
        assert run.status.value == "error"
        assert run.failure_stage is not None and run.failure_stage.value == "automatic_extraction"
        assert (
            run.failure_code is not None and run.failure_code.value == "automatic_extraction_failed"
        )
        assert run.safe_failure_message == "OpenAI returned HTTP 503 during generation."
        assert run.completed_at is not None and run.completed_at >= run.started_at
        (capture,) = repository.list_source_captures()
        assert run.source_id == capture.source_id
        assert archive.read_raw_source(capture.blob_id) == source.read_bytes()
        assert run.document_id and run.representation_id and run.provenance_activity_id
        checkpoints = repository.list_ingestion_paragraph_checkpoints(run.id)
        assert checkpoints == checkpoints_before_failure
        (checkpoint,) = checkpoints
        assert checkpoint.ordinal == 0
        assert archive.read_hybrid_paragraph_receipt(checkpoint.receipt_id)
        (failed,) = (
            item for item in repository.list_model_runs() if item.status.value == "runtime_failed"
        )
        task = repository.get_extraction_task(failed.extraction_task_id)
        assert task is not None and task.task_type == "hybrid_mention_proposal"
        assert failed.error_message == run.safe_failure_message

    monkeypatch.delenv("OPENAI_API_KEY")
    readback = subprocess.run(
        [
            str(Path(sys.executable).with_name("kotekomi")),
            *base,
            "ingestions",
            "show",
            run.id,
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert readback.returncode == 0, readback.stderr
    saved = json.loads(readback.stdout)
    assert saved["status"] == "error"
    assert saved["completed_at"] is not None
    assert saved["failure_stage"] == "automatic_extraction"
    assert saved["failure_code"] == "automatic_extraction_failed"
    assert saved["safe_failure_message"] == run.safe_failure_message
