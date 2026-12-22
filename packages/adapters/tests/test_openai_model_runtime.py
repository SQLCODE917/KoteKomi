"""Offline provider boundary checks."""

import hashlib
import json
from asyncio import CancelledError

import httpx
import pytest
from kotekomi_adapters.openai_model_runtime import OPENAI_ENDPOINT, OPENAI_MODEL, OpenAIModelRuntime
from kotekomi_application import ModelRuntimeResponseError
from kotekomi_application.token_measurement import token_measurement_purpose


def _runtime(transport: httpx.MockTransport) -> OpenAIModelRuntime:
    return OpenAIModelRuntime(
        endpoint=OPENAI_ENDPOINT,
        model=OPENAI_MODEL,
        timeout_seconds=1,
        context_tokens=16384,
        max_output_tokens=2048,
        transport=transport,
    )


@pytest.mark.parametrize("count", [True, -1, "42", None])
def test_reject_bad_measurement_and_cache_only_success(
    monkeypatch: pytest.MonkeyPatch, count: object
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(
            200,
            json={
                "object": "response.input_tokens",
                "input_tokens": count if len(calls) == 1 else 42,
            },
        )

    runtime = _runtime(httpx.MockTransport(respond))
    with pytest.raises(ModelRuntimeResponseError, match="UTF-8"):
        runtime.count_tokens(bytes([255]))
    with pytest.raises(ModelRuntimeResponseError, match="Invalid"):
        runtime.count_tokens(b"one")
    assert runtime.count_tokens(b"one") == runtime.count_tokens(b"one") == 42
    assert calls == ["/v1/responses/input_tokens"] * 2


def test_wrong_snapshot_is_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    runtime = _runtime(
        httpx.MockTransport(lambda _: httpx.Response(200, json={"object": "model", "id": "other"}))
    )
    status = runtime.check_readiness()
    assert status.reachable and not status.ready and not status.model_available


@pytest.mark.parametrize(
    ("code", "kind", "expected"),
    [
        ("credit_balance_exhausted", "insufficient_quota", "credit_balance_exhausted"),
        ("project_spend_limit_exceeded", "insufficient_quota", "project_spend_limit_exceeded"),
        ("api_key_spend_limit_exceeded", None, "api_key_spend_limit_exceeded"),
        ("organization_usage_limit_exceeded", None, "organization_usage_limit_exceeded"),
        ("organization_spend_limit_exceeded", None, "organization_spend_limit_exceeded"),
        (None, "insufficient_quota", "insufficient_quota"),
        ("rate_limit_exceeded", "tokens", "rate_limit_exceeded"),
        ("slow_down", "rate_limit_error", "slow_down"),
        (None, "rate_limit_error", "rate_limit_error"),
        ("private detail", "another private detail", "unknown"),
        (["bad shape"], None, "unknown"),
    ],
)
def test_token_count_429_reports_only_known_reasons(
    monkeypatch: pytest.MonkeyPatch, code: object, kind: str | None, expected: str
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    calls: list[str] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        error = {"code": code, "type": kind, "message": "fixture private detail"}
        return httpx.Response(429, json={"error": error})

    runtime = _runtime(httpx.MockTransport(respond))
    with pytest.raises(ModelRuntimeResponseError) as raised:
        runtime.count_tokens(b"sample")
    assert str(raised.value) == f"OpenAI returned HTTP 429 during token counting ({expected})."
    assert calls == ["/v1/responses/input_tokens"]


def test_token_measurements_distinguish_digest_scope_and_cache_hits(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    monkeypatch.setenv("OPENAI_API_KEY", "fixture-credential-marker")
    calls: list[httpx.Request] = []

    def respond(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 0})

    transport = httpx.MockTransport(respond)
    first = _runtime(transport)
    logical = b"private fixture prompt"
    caplog.set_level("DEBUG", logger="kotekomi.token_measurement")
    with token_measurement_purpose("planning_fit"):
        assert first.count_tokens(logical) == 0
    with token_measurement_purpose("manifest_verification"):
        assert first.count_tokens(logical) == 0
    assert first.count_tokens(logical + b"!") == 0
    assert _runtime(transport).count_tokens(logical) == 0
    records = [json.loads(record.message) for record in caplog.records]
    assert [item["cache"] for item in records] == ["miss", "hit", "miss", "miss"]
    assert [item["purpose"] for item in records] == [
        "planning_fit",
        "manifest_verification",
        "direct",
        "direct",
    ]
    assert len(calls) == 3
    original, repeat, different, fresh = records
    assert original["logical_input_sha256"] == hashlib.sha256(logical).hexdigest()
    assert original["scope"] == repeat["scope"] == different["scope"] != fresh["scope"]
    digest = original["measured_input_sha256"]
    assert digest == repeat["measured_input_sha256"] == fresh["measured_input_sha256"]
    assert digest != different["measured_input_sha256"]
    formatted = json.dumps(
        json.loads(calls[0].content), sort_keys=True, separators=(",", ":")
    ).encode()
    assert digest == hashlib.sha256(formatted).hexdigest()
    assert "private fixture prompt" not in caplog.text
    assert "fixture-credential-marker" not in caplog.text


def test_cancelled_measurement_is_not_cached_or_logged_as_success(
    monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    calls = 0

    def respond(_request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        if calls == 1:
            raise CancelledError
        return httpx.Response(200, json={"object": "response.input_tokens", "input_tokens": 44})

    monkeypatch.setenv("OPENAI_API_KEY", "fixture")
    caplog.set_level("DEBUG", logger="kotekomi.token_measurement")
    runtime = _runtime(httpx.MockTransport(respond))
    with pytest.raises(CancelledError):
        runtime.count_tokens(b"cancel then retry")
    assert runtime.count_tokens(b"cancel then retry") == 44
    assert runtime.count_tokens(b"cancel then retry") == 44
    records = [json.loads(record.message) for record in caplog.records]
    assert [(item["cache"], item["status"], item["tokens"]) for item in records] == [
        ("miss", "cancelled", None),
        ("miss", "measured", 44),
        ("hit", "measured", 44),
    ]
    assert calls == 2
