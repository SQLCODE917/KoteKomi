import sys
from pathlib import Path

import pytest
from kotekomi_adapters.correlated_worker_transport import (
    CorrelatedWorkerExchange,
    SubprocessCorrelatedWorkerTransport,
)
from kotekomi_adapters.hanlp_predicate_arguments import HanlpConfig, HanlpPredicateArgumentAdapter
from kotekomi_application.predicate_argument_receipt import PredicateArgumentUnavailable


class Worker:
    def __init__(self, reply: dict[str, object]) -> None:
        self.reply = reply
        self.discarded = False
        self.closed = False
        self.requests: list[dict[str, object]] = []

    def request(self, payload: dict[str, object]) -> CorrelatedWorkerExchange:
        self.requests.append(payload)
        return CorrelatedWorkerExchange("test", self.reply, b"{}")

    def discard(self) -> None:
        self.discarded = True

    def close(self) -> None:
        self.closed = True


@pytest.fixture
def config(tmp_path: Path) -> HanlpConfig:
    model = tmp_path / "model"
    model.mkdir()
    (model / "model.pt").write_bytes(b"test")
    (model / "srl_vocabs.json").write_bytes(b"roles")
    (model / "config.json").write_text(
        '{"transform":{"transforms":[{"classpath":"hanlp.common.transform.NormalizeToken",'
        '"mapper":{"’":"\'"}}]}}'
    )
    cache = tmp_path / "hf"
    cache.mkdir()
    (cache / "tokenizer.json").write_bytes(b"tokenizer")
    return HanlpConfig(tmp_path / "python", model, cache, "cpu")


def test_batch_preserves_coordinates_and_normalizes_only_pinned_echo(config: HanlpConfig) -> None:
    reply: dict[str, object] = {
        "schema_version": "hanlp_srl_response_v1",
        "model_fingerprint": config.model_fingerprint,
        "token_echo": [["The", "mayor", "announced", "it"], ["It", "was", "'"]],
        "frames": [
            [[["The mayor", "ARG0", 0, 2], ["announced", "PRED", 2, 3], ["it", "ARG1", 3, 4]]],
            [],
        ],
    }
    worker = Worker(reply)
    adapter = HanlpPredicateArgumentAdapter(config, transport=worker)
    windows = (("The", "mayor", "announced", "it"), ("It", "was", "’"))
    first, second = adapter.propose(windows)
    assert first.token_echo == windows[0]
    assert first.frames[0][2].start == 3
    assert first.frames[0][2].display_text == "it"
    assert second.token_echo == windows[1] and second.frames == ()
    assert len(worker.requests) == 1
    assert worker.requests[0]["windows"] == [list(w) for w in windows]
    adapter.close()
    assert worker.closed


@pytest.mark.parametrize("bad", ["fingerprint", "echo", "count", "range", "shape", "worker"])
def test_reject_bad_output_without_repair_or_partial_receipt(config: HanlpConfig, bad: str) -> None:
    reply: dict[str, object] = {
        "schema_version": "hanlp_srl_response_v1",
        "model_fingerprint": config.model_fingerprint,
        "token_echo": [["Mayor", "said"]],
        "frames": [[[["said", "PRED", 1, 2]]]],
    }
    if bad == "fingerprint":
        reply["model_fingerprint"] = "f" * 64
    elif bad == "echo":
        reply["token_echo"] = [["Other", "said"]]
    elif bad == "count":
        reply["frames"] = []
    elif bad == "range":
        reply["frames"] = [[[["said", "PRED", 1, 3]]]]
    elif bad == "shape":
        reply["frames"] = [[[["said", "PRED", True, 2]]]]
    else:
        reply = {"schema_version": "hanlp_srl_failure_v1", "failure": "resource unavailable"}
    worker = Worker(reply)
    adapter = HanlpPredicateArgumentAdapter(config, transport=worker)
    with pytest.raises(PredicateArgumentUnavailable):
        adapter.propose((("Mayor", "said"),))
    assert worker.discarded


def test_fingerprint_changes_when_model_or_cache_changes(config: HanlpConfig) -> None:
    old = config.model_fingerprint
    (config.model_directory / "model.pt").write_bytes(b"changed")
    changed = HanlpConfig(config.python_executable, config.model_directory, config.hf_home, "cpu")
    assert changed.model_fingerprint != old
    (config.hf_home / "tokenizer.json").write_bytes(b"changed tokenizer")
    assert (
        HanlpConfig(
            config.python_executable, config.model_directory, config.hf_home, "cpu"
        ).model_fingerprint
        != changed.model_fingerprint
    )


def test_real_worker_channel_returns_canonical_typed_failure() -> None:
    worker = Path(__file__).resolve().parents[3] / "scripts" / "hanlp_srl_worker.py"
    transport = SubprocessCorrelatedWorkerTransport(
        python_executable=Path(sys.executable),
        worker_script=worker,
        timeout_seconds=5,
    )
    try:
        response = transport.request({"schema_version": "wrong"}).payload
        assert response == {
            "schema_version": "hanlp_srl_failure_v1",
            "failure": "Unsupported HanLP worker request.",
        }
    finally:
        transport.close()


def test_resource_manifest_cannot_mutate_configured_identity(config: HanlpConfig) -> None:
    copied = config.resource_manifest
    original = copied["model"]["model.pt"]
    copied["model"]["model.pt"] = "f" * 64
    assert config.resource_manifest["model"]["model.pt"] == original


def test_real_worker_rejects_changed_manifest_fingerprint_before_model_load(
    config: HanlpConfig,
) -> None:
    worker = Path(__file__).resolve().parents[3] / "scripts" / "hanlp_srl_worker.py"
    transport = SubprocessCorrelatedWorkerTransport(
        python_executable=Path(sys.executable),
        worker_script=worker,
        timeout_seconds=5,
    )
    try:
        response = transport.request(
            {
                "schema_version": "hanlp_srl_request_v1",
                "model_directory": str(config.model_directory),
                "hf_home": str(config.hf_home),
                "device": config.device,
                "model_fingerprint": "f" * 64,
                "resource_manifest": config.resource_manifest,
                "windows": [["One"]],
            }
        ).payload
        assert response["schema_version"] == "hanlp_srl_failure_v1"
        assert (
            response["failure"]
            == "HanLP resource manifest does not match the pinned model fingerprint."
        )
    finally:
        transport.close()
