"""Exercise the exact embedded launcher, fresh real source and worker export."""

import asyncio
import importlib.util
import json
import os
import shutil
import socket
import sys
from pathlib import Path
from tempfile import TemporaryDirectory

import httpx
import pytest

DIRECTORY = Path(__file__).parent
SHA = "a" * 40


def load(name):
    spec = importlib.util.spec_from_file_location("hp1_support_" + name, DIRECTORY / f"{name}.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(autouse=True)
def offline(monkeypatch):
    monkeypatch.syspath_prepend(str(DIRECTORY))
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)

    def refuse(*args, **kwargs):
        raise AssertionError("Network is disabled for mock proof.")

    monkeypatch.setattr(socket.socket, "connect", refuse)
    monkeypatch.setattr(socket.socket, "connect_ex", refuse)


@pytest.fixture
def state(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    source = Path(os.environ["HP1_CONTROLS"])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        shutil.copytree(source / "capture", root / "capture")
        for name in (
            "pdf-controls.json",
            "partial-control.json",
            "complete-control.json",
            "capture-control.json",
        ):
            shutil.copyfile(source / name, root / name)
        yield root


@pytest.mark.parametrize(
    "mode",
    [
        "success",
        "omission",
        "abstain",
        "bad-span",
        "denied",
        "unsupported-context",
        "usage-unbound",
        "token-failure",
        "invalid-generation",
        "second-generation",
        "too-long",
        "bad-controls",
        "wrong-source",
        "changed-bytes",
        "same-span-wrong-source",
        "same-span-changed-text",
        "nonmock-transport",
    ],
)
def test_actual_task_to_worker_artifact(state, mode, monkeypatch):
    scope = vars(load("mock_hp1"))
    monkeypatch.setitem(sys.modules, "controls", load("controls"))
    worker_export = load("export").export
    trace = []

    def respond(request):
        body = json.loads(request.content)
        trace.append((request.url.path, body))
        assert request.url.host == "api.openai.com"
        assert request.headers["Authorization"] == "Bearer fixture-token"
        if request.url.path.endswith("input_tokens"):
            if mode == "token-failure":
                return httpx.Response(401, json={"error": "private-fake-body"})
            return httpx.Response(
                200,
                json={
                    "object": "response.input_tokens",
                    "input_tokens": 400_000 if mode == "too-long" else len(body["input"].encode()),
                },
            )
        assert request.url.path == "/v1/responses" and body["service_tier"] == "default"
        assert body["max_output_tokens"] == 2048 and body["store"] is False
        if mode == "invalid-generation":
            return httpx.Response(200, json={"error": "private-fake-body"})
        assert "task: select_mention_occurrence_ranges" in body["input"]
        assert "source_occurrence_catalog:" in body["input"]
        assert "o1 | HealthyJoCo" in body["input"]
        assert "Jamie Gade" not in body["input"]
        answer = {
            "abstain": "abstain: no relevant mention",
            "omission": "mention: s1 | o9 | o9",
            "bad-span": "mention: s1 | o9999 | o9999",
        }.get(mode, "mention: s1 | o1 | o1")
        return httpx.Response(
            200,
            json={
                "object": "response",
                "model": scope["MODEL"],
                "status": "completed",
                "output": [
                    {
                        "type": "message",
                        "role": "assistant",
                        "status": "completed",
                        "content": [{"type": "output_text", "text": answer}],
                    }
                ],
                "usage": {
                    "input_tokens": len(body["input"].encode())
                    + (257 if mode == "usage-unbound" else 0),
                    "output_tokens": 10,
                },
            },
        )

    if mode == "second-generation":
        original = scope["proposal"]

        def twice(checkout, ledger, archive, runtime, binding, paragraph):
            first = original(checkout, ledger, archive, runtime, binding, paragraph)
            try:
                asyncio.run(runtime._send("/responses", trace[-1][1]))
            except scope["ModelRuntimeResponseError"]:
                return first
            raise AssertionError("Second generation was able to send.")

        scope["proposal"] = twice
    if mode == "bad-controls":
        (state / "partial-control.json").write_text("changed")
    if mode == "wrong-source":
        next((state / "capture/archive/sources/raw").glob("blb_510e*.bin")).unlink()
    if mode == "changed-bytes":
        next((state / "capture/archive/sources/raw").glob("blb_510e*.bin")).write_bytes(
            b"wrong PDF"
        )
    if mode in {"same-span-wrong-source", "same-span-changed-text"}:
        from hashlib import sha256

        from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

        if mode == "same-span-wrong-source":
            fetch = SQLiteLedgerRepository.get_document

            def foreign_source(ledger, record_id):
                document = fetch(ledger, record_id)
                return type(document).model_validate(
                    {**document.model_dump(), "source_id": "src_" + "a" * 24}
                )

            monkeypatch.setattr(SQLiteLedgerRepository, "get_document", foreign_source)
        else:
            fetch = SQLiteLedgerRepository.get_document_representation_bundle

            def changed_text(ledger, record_id):
                bundle = fetch(ledger, record_id)
                views = []
                for view in bundle.text_views:
                    if view.kind.value == "logical":
                        text = view.text[:1797] + "!" + view.text[1798:]
                        view = type(view).model_validate(
                            {
                                **view.model_dump(),
                                "text": text,
                                "content_digest": sha256(text.encode()).hexdigest(),
                            }
                        )
                    views.append(view)
                return bundle.model_copy(update={"text_views": tuple(views)})

            monkeypatch.setattr(
                SQLiteLedgerRepository, "get_document_representation_bundle", changed_text
            )
    if mode == "unsupported-context":
        monkeypatch.setattr(scope["provider"], "_CONTEXT_LIMIT", 399_999)
    transport = httpx.MockTransport(respond) if mode != "nonmock-transport" else None
    code = scope["run"](
        Path.cwd(),
        state / "capture",
        cap=scope["CAP"] - 1 if mode == "denied" else scope["CAP"],
        transport=transport,
        token="fixture-token" if transport else None,
    )
    output = state / "worker.json"
    outcome = "success" if code == 0 else "failure"
    result = worker_export(state, output, SHA, outcome)
    paid_path = state / "paid-rehearsal.json"
    paid = worker_export(state, paid_path, SHA, outcome, paid=True)
    assert paid["measurement"] == result["measurement"]
    assert paid["first_provider_phase"] == ("token counting" if trace else None)
    assert (paid["model_usage"] is None) == (not paid["measurement"]["completed"])
    assert paid["actual_billed_usd"] is None
    assert "fixture-token" not in paid_path.read_text()
    expected = {
        "success": ("occurrence_selected", 1, None, 0),
        "omission": ("valid_omission", 1, None, 0),
        "abstain": ("abstained", 1, None, 0),
        "bad-span": ("occurrence_refused", 1, None, 0),
        "denied": ("admission_denied", 0, None, 0),
        "unsupported-context": ("admission_denied", 0, None, 0),
        "usage-unbound": ("provider_failed", 1, "generation", 0.309216),
        "token-failure": ("provider_failed", 0, "token counting", 0),
        "invalid-generation": ("provider_failed", 1, "generation", 0.309216),
        "second-generation": ("budget_stopped", 1, None, 0),
        "too-long": ("task_preflight_refused", 0, None, 0),
        "bad-controls": ("admission_denied", 0, None, 0),
        "wrong-source": ("source_refused", 0, None, 0),
        "changed-bytes": ("source_refused", 0, None, 0),
        "same-span-wrong-source": ("source_refused", 0, None, 0),
        "same-span-changed-text": ("source_refused", 0, None, 0),
        "nonmock-transport": ("admission_denied", 0, None, 0),
    }[mode]
    measure = result["measurement"]
    assert (
        result["status"],
        measure["generation_requests"],
        measure["phase"],
        result["outstanding_usd"],
    ) == expected
    assert measure["generation_requests"] == sum(path == "/v1/responses" for path, _ in trace)
    assert measure["count_requests"] == sum(path.endswith("input_tokens") for path, _ in trace)
    assert len(trace) <= 13
    assert result["actual_billed_usd"] is None
    assert result["tested_sha"] == load("binding").BASE and result["runner_sha"] == SHA
    assert result["scope"] == "one_normal_hp1_mention_occurrence_proposal"
    assert result["specialists_used"] == [] and not result["quote_evaluated"]
    content = output.read_text()
    assert not any(s in content for s in ("private-fake-body", "mock-only-key", str(state)))
    for field in ("partial", "complete"):
        if mode == "bad-controls":
            assert result["controls"] is None
            break
        assert (
            result["controls"][field]["sha256"]
            == json.loads((state / "pdf-controls.json").read_text())[field]["sha256"]
        )
    if mode in {"denied", "unsupported-context", "bad-controls", "wrong-source"}:
        assert not trace
    if mode in {"success", "omission", "bad-span", "abstain"}:
        assert code == int(mode == "bad-span") and measure["completed"] == 1
        assert result["source_witness"]["range"] == [1613, 1624]
        assert measure["task"]["target_occurrence_selected"] == (mode == "success")
        assert measure["task"]["rejected"] == int(mode == "bad-span")
    if mode in {"success", "omission", "abstain", "second-generation"}:
        from kotekomi_adapters import sqlite_ledger_transaction

        receipt = measure["task"]
        with sqlite_ledger_transaction(state / "capture/ledger.db", create=False) as ledger:
            saved = ledger.get_model_run(receipt["model_run_id"])
            task = ledger.get_extraction_task(receipt["task_id"])
            assert saved is not None and saved.output_digest == receipt["output_sha256"]
            assert task is not None and task.context_manifest_id == receipt["manifest_id"]
            manifest = ledger.get_context_manifest_artifact(task.context_manifest_id)
            assert (
                manifest is not None
                and manifest.representation_id == result["source_witness"]["representation_id"]
            )
            assert manifest.manifest_digest == task.context_manifest_digest
            unit = ledger.get_analysis_unit_artifact(manifest.analysis_unit_id)
            assert unit is not None and unit.payload["focus_node_ids"] == [
                result["source_witness"]["node_id"]
            ]
            assert saved.extraction_task_id == task.id and len(ledger.list_model_runs()) == 1
            assert ledger.list_proposed_changes() == ledger.list_assertions() == ()
        if mode == "second-generation":
            assert receipt["target_occurrence_selected"]
    proof = os.environ.get("HP1_TEST_REPORTS")
    if proof:
        assert "OPENAI_API_KEY" not in os.environ
        shutil.copyfile(output, Path(proof) / f"mock-{mode}.json")
        shutil.copyfile(paid_path, Path(proof) / f"paid-rehearsal-{mode}.json")
    if mode == "success":
        receipt_path = state / "capture" / "measurement.json"
        receipt = json.loads(receipt_path.read_text())
        receipt["source_witness"]["representation_id"] = "rep_" + "a" * 24
        receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
        altered = worker_export(state, paid_path, SHA, outcome, paid=True)
        assert altered["status"] == "measurement_inconclusive"
        assert altered["model_usage"] is None
    old = len(trace)
    assert scope["run"](Path.cwd(), state / "capture", transport=transport) == 1
    assert len(trace) == old


@pytest.mark.parametrize("stage", ["assets", "partial", "complete", "capture", "nist"])
def test_unexpected_errors_have_closed_phase_codes(stage, tmp_path, monkeypatch):
    control = load("controls")

    def fail(*args, **kwargs):
        raise RuntimeError("untrusted exception body")

    if stage == "assets":
        monkeypatch.setattr(control, "snapshots", fail)
    else:
        monkeypatch.setattr(control, "snapshots", lambda *_: None)

        def paired(root, hub, report, active):
            if stage == "nist":
                for name in ("partial", "complete", "capture"):
                    report[name] = {"status": "passed"}
            else:
                active[0] = stage
                fail()

        monkeypatch.setattr(control, "paired_controls", paired)
        if stage == "nist":
            monkeypatch.setattr(control.subprocess, "run", fail)
        else:
            from types import SimpleNamespace

            monkeypatch.setattr(
                control,
                "subprocess",
                SimpleNamespace(run=lambda *args, **kwargs: SimpleNamespace(returncode=0)),
            )
    assert control.controls(tmp_path, tmp_path) == 1
    raw = (tmp_path / "pdf-controls.json").read_text()
    assert json.loads(raw)[stage] == {"status": "failed", "code": f"{stage}_runtime"}
    assert "untrusted" not in raw


def test_failed_capture_preserves_independent_parser_results(state, monkeypatch):
    monkeypatch.setitem(sys.modules, "controls", load("controls"))
    publish = load("export").publish_keyless
    report_path = state / "pdf-controls.json"
    report = json.loads(report_path.read_text())
    report["capture"] = {"status": "failed", "code": "paragraph_bytes"}
    report_path.write_text(json.dumps(report), encoding="utf-8")
    output = state / "proof.json"
    assert publish(state, output, SHA, "1", ["success", "success", "failure", "skipped"]) == 1
    proof = json.loads(output.read_text())
    assert proof["first_failure"] == "paragraph_bytes"
    for stage in ("partial", "complete", "nist"):
        assert proof["controls"][stage]["status"] == "passed"
    assert proof["mock_cases"] == {} and proof["external_provider_requests"] == 0


def test_paid_export_reports_unstarted_phase_on_keyless_control_failure(state, monkeypatch):
    monkeypatch.setitem(sys.modules, "controls", load("controls"))
    export = load("export").export
    report_path = state / "pdf-controls.json"
    report = json.loads(report_path.read_text())
    report["capture"] = {"status": "failed", "code": "paragraph_bytes"}
    report_path.write_text(json.dumps(report), encoding="utf-8")
    data = export(state, state / "worker.json", SHA, "skipped", paid=True)
    assert data["status"] == "measurement_skipped"
    assert data["first_provider_phase"] is data["model_usage"] is data["measurement"] is None
    assert data["controls"]["capture"]["code"] == "paragraph_bytes"


@pytest.mark.parametrize("fault", [None, "rerun", "forced", "wrong_parent", "extra_file", "bytes"])
def test_immutable_activation_gate(tmp_path, monkeypatch, fault):
    guard = load("guard")
    parent, head = "b" * 40, "c" * 40
    event = tmp_path / "push.json"
    event.write_text(
        json.dumps(
            {
                "ref": guard.REF,
                "before": parent,
                "after": head,
                "created": False,
                "deleted": False,
                "forced": fault == "forced",
            }
        ),
        encoding="utf-8",
    )
    environment = {
        "GITHUB_SHA": head,
        "REVIEWED_PARENT": parent,
        "GITHUB_REPOSITORY": guard.REPO,
        "GITHUB_REF": guard.REF,
        "GITHUB_EVENT_NAME": "push",
        "GITHUB_EVENT_PATH": str(event),
        "GITHUB_RUN_ATTEMPT": "2" if fault == "rerun" else "1",
    }
    template = (DIRECTORY / "paid-workflow.yml.in").read_bytes()

    def git(root, *args):
        if args == ("status", "--porcelain"):
            return b""
        if args == ("rev-parse", "HEAD"):
            return (head if root == "carrier" else guard.BASE).encode()
        if args[:3] == ("show", "-s", "--format=%P"):
            if args[3] == parent:
                return (("d" * 40) if fault == "wrong_parent" else guard.CORRECTION).encode()
            return parent.encode()
        if args[:1] == ("diff",):
            extra = "M\tpyproject.toml\n" if fault == "extra_file" else ""
            return f"A\t{guard.ACTIVE}\n{extra}".encode()
        if args[-1] == f"{parent}:{guard.TEMPLATE}":
            return template
        if args[-1] == f"{head}:{guard.ACTIVE}":
            return template.replace(guard.MARKER, parent.encode()) + (
                b"# changed" if fault == "bytes" else b""
            )
        raise AssertionError(args)

    monkeypatch.setattr(guard, "git", git)
    if fault is None:
        guard.verify("tested", "carrier", environment)
    else:
        with pytest.raises(ValueError):
            guard.verify("tested", "carrier", environment)
