"""Exercise the exact embedded launcher, fresh real source and worker export."""

import asyncio
import importlib.util
import json
import os
import shutil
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


def launcher():
    template = (DIRECTORY / "workflow.yml.in").read_text(encoding="utf-8")
    raw = template.split("          # Begin exact Python launcher\n", 1)[1].split(
        "          PY\n", 1
    )[0]
    scope = {"__name__": "hp1_exact_workflow"}
    exec(
        compile("\n".join(line[10:] for line in raw.splitlines()), "hp1_exact_workflow", "exec"),
        scope,
    )
    return scope


@pytest.fixture
def state(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    source = Path(os.environ["HP1_CONTROLS"])
    with TemporaryDirectory() as directory:
        root = Path(directory)
        shutil.copytree(source / "capture", root / "capture")
        for name in ("pdf-controls.json", "partial-control.json", "complete-control.json"):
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
    ],
)
def test_actual_task_to_worker_artifact(state, mode, monkeypatch):
    scope = launcher()
    monkeypatch.setitem(sys.modules, "controls", load("controls"))
    worker_export = load("export").export
    trace = []

    def respond(request):
        body = json.loads(request.content)
        trace.append((request.url.path, body))
        assert request.url.host == "api.openai.com"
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

        def twice(checkout, ledger, archive, runtime, paragraph):
            first = original(checkout, ledger, archive, runtime, paragraph)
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
    if mode == "unsupported-context":
        monkeypatch.setattr(scope["provider"], "_CONTEXT_LIMIT", 399_999)
    transport = httpx.MockTransport(respond)
    code = scope["run"](
        Path.cwd(),
        state / "capture",
        "mock-only-key",
        cap=scope["CAP"] - 1 if mode == "denied" else scope["CAP"],
        transport=transport,
    )
    output = state / "worker.json"
    result = worker_export(state, output, SHA, "success" if code == 0 else "failure")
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
    assert result["tested_sha"] == scope["BASE"] and result["runner_sha"] == SHA
    assert result["scope"] == "one_normal_hp1_mention_occurrence_proposal"
    assert result["specialists_used"] == [] and not result["quote_evaluated"]
    content = output.read_text()
    assert not any(s in content for s in ("private-fake-body", "mock-only-key", str(state)))
    for field in ("partial", "complete"):
        if mode == "bad-controls":
            assert result["controls"] is None
            break
        assert result["controls"][field]["sha256"] == scope["CONTROL_DIGESTS"][field]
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
    old = len(trace)
    assert scope["run"](Path.cwd(), state / "capture", "mock-only-key", transport=transport) == 1
    assert len(trace) == old


@pytest.mark.parametrize(
    "fault", [None, "rerun", "forced", "wrong_checkout", "extra_path", "workflow_bytes"]
)
def test_guard_refuses_unreviewed_transition(fault, monkeypatch):
    guard = load("guard")

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    head, parent = "b" * 40, "c" * 40
    checkout, carrier = Path("tested"), Path("carrier")
    template = (DIRECTORY / "workflow.yml.in").read_bytes()
    active = template.replace(guard.MARKER, parent.encode())

    def git(root, *args):
        if args == ("rev-parse", "HEAD"):
            return (
                head if root == carrier else "d" * 40 if fault == "wrong_checkout" else guard.BASE
            ).encode()
        if args[:1] == ("status",):
            return b""
        if args[:3] == ("show", "-s", "--format=%P"):
            return (parent if args[-1] == head else guard.BASE).encode()
        if args[:1] == ("diff",) and args[-1] == head:
            extra = "M\tpyproject.toml\n" if fault == "extra_path" else ""
            return f"A\t{guard.WORKFLOW}\n{extra}".encode()
        if args[:1] == ("diff",):
            return "\n".join(f"A\t{guard.DIRECTORY}/{file}" for file in guard.SUPPORT).encode()
        if args[-1] == f"{head}:{guard.WORKFLOW}":
            return active + (b"# changed" if fault == "workflow_bytes" else b"")
        if args[-1] == f"{parent}:{guard.TEMPLATE}":
            return template
        raise AssertionError(args)

    monkeypatch.setattr(guard, "git", git)
    event = {
        "ref": guard.REF,
        "before": parent,
        "after": head,
        "created": False,
        "deleted": False,
        "forced": fault == "forced",
    }
    args = (
        checkout,
        carrier,
        parent,
        head,
        event,
        "SQLCODE917/KoteKomi",
        guard.REF,
        "push",
        "2" if fault == "rerun" else "1",
    )
    if fault:
        with pytest.raises(ValueError):
            guard.check(*args)
    else:
        guard.check(*args)
