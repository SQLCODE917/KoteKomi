from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

import export_evidence as exporter
import guard
import pytest
import yaml

HERE = Path(__file__).parent
TEMPLATE = (HERE / "workflow.yml.in").read_bytes()
WORKFLOW = yaml.load(TEMPLATE, Loader=yaml.BaseLoader)
STEPS = WORKFLOW["jobs"]["baseline"]["steps"]
LAUNCHER = next(step["run"] for step in STEPS if step.get("id") == "measure")

FAKE_EVALUATOR = r"""
import os
import subprocess
import sys
from pathlib import Path
from types import SimpleNamespace

import httpx
from kotekomi_adapters import openai_model_runtime as runtime

def inspect_run(*_):
    raise AssertionError("The verbose trusted exporter must be replaced.")

def evaluate(root, models, budget):
    # Probe the Python process and an actual child without exposing the synthetic value.
    assert "OPENAI_API_KEY" not in os.environ and "PYTHONPATH" not in os.environ
    if Path("/proc/self/environ").exists():
        assert b"OPENAI_API_KEY=" not in Path("/proc/self/environ").read_bytes()
    subprocess.run(
        [sys.executable, "-I", "-c",
         'import os; assert "OPENAI_API_KEY" not in os.environ; '
         'assert "PYTHONPATH" not in os.environ; '
         'assert not os.path.exists("/proc/self/fd/3")'],
        check=True,
        close_fds=False,
    )

    def response(request):
        assert request.url.host == "api.openai.com"
        assert request.headers["authorization"] == "Bearer synthetic-test-only"
        if os.environ["FAKE_PROVIDER_FAILURE"] == "true":
            return httpx.Response(503, text="private-test-marker")
        return httpx.Response(200, json={"object": "model", "id": runtime.OPENAI_MODEL})

    adapter = runtime.OpenAIModelRuntime(
        endpoint=runtime.OPENAI_ENDPOINT, model=runtime.OPENAI_MODEL,
        timeout_seconds=1, context_tokens=16384, max_output_tokens=2048,
        budget=budget, transport=httpx.MockTransport(response),
    )
    ready = adapter.check_readiness()
    if not ready.ready:
        raise RuntimeError("private-test-marker")
    budget.reserve(16384, 2048)
    assert budget.reserved == 30_921_600
    if os.environ["FAKE_BUDGET_STOP"] == "true":
        for _ in range(2):
            budget.settle(400_000, 2048)
            budget.reserve(16384, 2048)
        budget.settle(400_000, 2048)
        budget.reserve(16384, 2048)
        raise AssertionError("A fourth reservation should not fit.")
    budget.settle(101, 1)
    inspect_run(root/"ledger.db", root/"archive", SimpleNamespace(
        ingestion_code=0, ingestion_run_id="igr_fixture", composition_error=None,
    ))
"""


def test_workflow_separates_secret_upload_and_checkouts():
    (paid,) = [step for step in STEPS if "OPENAI_API_KEY" in step.get("env", {})]
    assert TEMPLATE.count(b"secrets.") == 1
    assert paid["id"] == "measure"
    assert "steps.preflight.outcome == 'success'" in paid["if"]
    assert "steps.admission.outputs.authorized == 'true'" in paid["if"]
    assert "github.run_attempt == 1" in paid["if"]
    assert STEPS[1]["with"]["ref"] == guard.BASE
    preflight = STEPS[STEPS.index(paid) - 1]
    assert preflight["id"] == "preflight"
    assert preflight["env"]["HF_HUB_OFFLINE"] == "1"
    assert "HTTP_PROXY" not in paid["env"]
    assert all(test in preflight["run"] for test in exporter.PDF_TESTS)
    assert preflight["run"].count("--report-pytest") == 1
    assert any("--provision-docling" in step.get("run", "") for step in STEPS)
    assert "-I -B -" in LAUNCHER and "unset OPENAI_API_KEY PYTHONPATH" in LAUNCHER
    assert "carrier" not in LAUNCHER and "constrained_input" not in LAUNCHER
    assert "test -s" in STEPS[-2]["run"]
    assert "steps.export.outcome == 'success'" in STEPS[-1]["if"]
    assert STEPS[-1]["with"]["if-no-files-found"] == "error"


def test_gate_requires_one_forward_workflow_only_activation():
    before, after = "1" * 40, "2" * 40
    event = dict(
        ref=guard.REF, before=before, after=after, created=False, forced=False, deleted=False
    )
    args = dict(
        repository=guard.REPOSITORY,
        ref=guard.REF,
        event_name="push",
        attempt="1",
        event=event,
        reviewed_parent=before,
        head=after,
        parents=[before],
        checkpoint_parents=[guard.CHECKPOINT_BASE],
        checkpoint_paths=guard.CHECKPOINT_PATHS,
        changed=[f"M\t{guard.WORKFLOW}"],
        reviewed_template=TEMPLATE,
        head_workflow=TEMPLATE.replace(guard.MARKER, before.encode()),
    )
    assert guard.authorized_transition(**args)
    for override in (
        {"attempt": "2"},
        {"event": event | {"before": after}},
        {"event": event | {"forced": True}},
        {"head_workflow": TEMPLATE},
        {"changed": [f"M\t{guard.WORKFLOW}", "M\tscripts/evaluate_release.py"]},
        {"checkpoint_paths": [f"M\t{guard.WORKFLOW}"]},
        {"checkpoint_parents": [before]},
        {"ref": "refs/heads/main"},
    ):
        assert not guard.authorized_transition(**(args | override))


@pytest.mark.parametrize(
    ("key_present", "provider_failure", "budget_stop", "expected_status", "expected_exit"),
    [
        (True, False, False, "complete", 0),
        (False, False, False, "setup_failed", 1),
        (True, True, False, "provider_failed", 1),
        (True, False, True, "budget_stopped", 1),
    ],
)
def test_exact_inline_launcher_offline(
    tmp_path, key_present, provider_failure, budget_stop, expected_status, expected_exit
):
    baseline = tmp_path / "baseline"
    (baseline / "scripts").mkdir(parents=True)
    (baseline / "scripts" / "evaluate_release.py").write_text(FAKE_EVALUATOR)
    (baseline / ".venv").symlink_to(Path(sys.executable).parent.parent, target_is_directory=True)
    root = tmp_path / "paid-baseline"
    root.mkdir()
    tripwire = tmp_path / "carrier"
    tripwire.mkdir()
    (tripwire / "sitecustomize.py").write_text(
        'raise RuntimeError("unexpected PYTHONPATH import")\n'
    )
    env = {
        "PATH": os.defpath,
        "HOME": str(tmp_path),
        "GITHUB_WORKSPACE": str(tmp_path),
        "RUNNER_TEMP": str(tmp_path),
        "RELEASE_MODELS": str(tmp_path),
        "PYTHONPATH": str(tripwire),
        "FAKE_PROVIDER_FAILURE": str(provider_failure).lower(),
        "FAKE_BUDGET_STOP": str(budget_stop).lower(),
        "PRIOR_BOUND_UNITS": "150000000",
    }
    if key_present:
        env["OPENAI_API_KEY"] = "synthetic-test-only"
    run = subprocess.run(
        ["/usr/bin/bash", "-c", LAUNCHER],
        cwd=baseline,
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert run.returncode == expected_exit, run
    out = (root / "measurement.json").read_text()
    assert "synthetic-test-only" not in out and "private-test-marker" not in out
    assert not (root / "measurement.tmp").exists()
    row = json.loads(out)
    assert row["status"] == expected_status
    if expected_status == "provider_failed":
        assert row["provider_reason"] == "service_unavailable"
    if expected_status == "budget_stopped":
        assert row["completed"] == 3 and row["in_flight_units"] == 0
    if expected_status == "complete":
        assert row == {
            "status": "complete",
            "provider_reason": None,
            "ingestion_run_id": "igr_fixture",
            "completed": 1,
            "input_tokens": 101,
            "output_tokens": 1,
            "in_flight_units": 0,
        }


@pytest.mark.parametrize(
    ("state", "step", "expected_status", "expected_bound"),
    [
        (None, "failure", "measurement_unreported", 100_000_000),
        (None, "skipped", "setup_failed", 100_000_000),
        ("provider_failed", "failure", "provider_failed", 100_000_000),
        ("complete", "success", "complete", 8_025),
    ],
)
def test_uncredentialed_opaque_receipt_export(
    tmp_path, monkeypatch, state, step, expected_status, expected_bound
):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setenv("PRIOR_BOUND_UNITS", "150000000")
    monkeypatch.setattr(
        exporter,
        "summarize",
        lambda *_: exporter.IngestionEvidence(
            "igr_fixture", "2026-12-19T14:00:00+00:00", "2026-12-19T14:01:00+00:00",
            1, 1, 0, 7, 0, 0, None,
        ),
    )
    if state:
        (tmp_path / "measurement.json").write_text(
            json.dumps(
                {
                    "status": state,
                    "ingestion_run_id": "igr_fixture",
                    "completed": 1,
                    "input_tokens": 101,
                    "output_tokens": 1,
                    "in_flight_units": 0 if state == "complete" else 30_921_600,
                    "raw": "private-test-marker",
                }
            )
        )
    path = tmp_path / "public-evidence.json"
    exporter.export(tmp_path, path, step)
    raw = path.read_text()
    assert "private-test-marker" not in raw and not path.with_suffix(".tmp").exists()
    evidence = json.loads(raw)
    assert evidence["status"] == expected_status
    assert evidence["worst_case_units"] == expected_bound
    assert evidence["prior_bound_units"] == 150_000_000
    assert evidence["cumulative_probe_bound_units"] == 150_000_000 + expected_bound
    if state == "complete":
        assert evidence["result"]["target"] is None  # Business result, not provider failure.


def test_reservation_keeps_both_prior_bookings_and_final_reserve():
    assert guard.reservation_limit(150_000_000) == 100_000_000
    for prior in (None, 0, 100_000_000, 200_000_000):
        with pytest.raises(ValueError):
            guard.reservation_limit(prior)


@pytest.mark.parametrize(
    ("fault", "exit_code", "expected", "diagnostic"),
    [
        ("", 0, True, "passed"),
        ('<failure message="PdfProcessingError: private-test-marker"/>', 1, False,
         "PdfProcessingError"),
        ('<skipped message="private-test-marker"/>', 0, False, "UnclassifiedTestFailure"),
        ("missing", 0, False, "UnclassifiedTestFailure"),
    ],
)
def test_preflight_requires_both_successful_conversions(
    tmp_path, monkeypatch, fault, exit_code, expected, diagnostic
):
    johnson, nist = sorted(exporter.PDF_TESTS)
    cases = [f'<testcase name="{johnson}"/>']
    if fault != "missing":
        cases.append(f'<testcase name="{nist}">{fault}</testcase>')
    xml = tmp_path / "preflight.xml"
    xml.write_text("<testsuite>" + "".join(cases) + "</testsuite>")
    summary = tmp_path / "summary"
    monkeypatch.setenv("GITHUB_STEP_SUMMARY", str(summary))
    assert exporter.report_pytest(xml, exit_code) is expected
    assert diagnostic in summary.read_text()
    assert "private-test-marker" not in summary.read_text()
