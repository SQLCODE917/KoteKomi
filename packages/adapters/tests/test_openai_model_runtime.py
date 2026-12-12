"""Offline provider boundary checks."""

import httpx
import pytest
from kotekomi_adapters.openai_model_runtime import OPENAI_ENDPOINT, OPENAI_MODEL, OpenAIModelRuntime
from kotekomi_application import ModelRuntimeResponseError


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
