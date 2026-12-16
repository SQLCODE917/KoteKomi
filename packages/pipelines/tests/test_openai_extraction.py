"""Exercise the real profile, Port, admission and Adapter with an offline HTTP boundary."""

from __future__ import annotations

import json
from dataclasses import replace
from pathlib import Path

import httpx
import pytest
from kotekomi_adapters.openai_budget import OpenAIExperimentBudget
from kotekomi_adapters.openai_model_runtime import OPENAI_MODEL, OpenAIModelRuntime
from kotekomi_application import (
    ExecutionSetting,
    ModelRuntimeDeadlineExceeded,
    ModelRuntimeResponseError,
    ModelRuntimeUnavailableError,
    generation_parameters_digest,
)
from kotekomi_pipelines.config import load_config
from kotekomi_pipelines.model_runtime import (
    build_model_runtime_readiness,
    build_model_task_runtime,
    generation_parameters,
    short_answer_limit,
)

from scripts.check_openai_extraction import main, smoke_config, synthetic_task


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
    "failure", ["model", "status", "output", "usage", "redirect", "rate", "timeout"]
)
def test_no_retry_or_unsafe_provider_diagnostics(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    cfg = smoke_config()
    runtime = build_model_task_runtime(cfg)
    task = synthetic_task(runtime, cfg)

    async def fail(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if failure == "timeout":
            raise TimeoutError()
        if failure in {"rate", "redirect"}:
            return httpx.Response(
                429 if failure == "rate" else 307,
                text="test-only",
                headers={"location": "https://example.org/"},
            )
        return httpx.Response(200, json={**_completed(), failure: "test-only"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", fail)
    error = ModelRuntimeDeadlineExceeded if failure == "timeout" else ModelRuntimeResponseError
    with pytest.raises(error) as raised:
        runtime.run_model_task(task)
    if failure == "rate":
        assert str(raised.value) == "OpenAI returned HTTP 429 during generation (unknown)."
    assert "test-only" not in str(raised.value)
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


def test_incomplete_generation_retains_reservation_and_stops_even_on_new_input(
    requests: list[httpx.Request], monkeypatch: pytest.MonkeyPatch
) -> None:
    config = smoke_config()
    budget = OpenAIExperimentBudget()
    runtime = OpenAIModelRuntime(
        endpoint=config.endpoint,
        model=config.model,
        timeout_seconds=config.timeout_seconds,
        context_tokens=config.context_tokens,
        max_output_tokens=config.max_output_tokens,
        budget=budget,
    )
    task = synthetic_task(runtime, config)

    async def incomplete(self: httpx.AsyncHTTPTransport, request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(200, json={"status": "incomplete"})

    monkeypatch.setattr(httpx.AsyncHTTPTransport, "handle_async_request", incomplete)
    with pytest.raises(ModelRuntimeResponseError, match="Invalid"):
        runtime.run_model_task(task)
    assert budget.stopped and budget.completed == 0
    assert budget.committed == config.context_tokens * 75 + config.max_output_tokens * 450
    with pytest.raises(ModelRuntimeResponseError, match="stopped"):
        runtime.count_tokens(b"different")
    assert len(requests) == 2
