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
