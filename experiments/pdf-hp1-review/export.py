"""Turn the one-task receipt into a worker artifact without accessing credentials."""

import json
import os
import re
import sys
from hashlib import sha256
from pathlib import Path

from controls import BASE, IDS, PDF_SHA, PINS

USD = 100_000_000
CAP = 30_921_600
SHA = r"[0-9a-f]{64}"
POSITIVE = {"occurrence_selected", "valid_omission", "abstained"}
TASK_STATUSES = {"succeeded", "abstained"} | {
    "input_blocked",
    "invalid_output",
    "runtime_failed",
    "output_archive_failed",
    "publish_failed",
}
STATUSES = (
    (TASK_STATUSES - {"succeeded"})
    | POSITIVE
    | {
        "admission_denied",
        "source_refused",
        "task_preflight_refused",
        "occurrence_refused",
        "provider_failed",
        "budget_stopped",
    }
)
CATEGORIES = {
    "credential_unavailable",
    "http_401",
    "http_403",
    "http_404",
    "http_503",
    "unexpected_http_status",
    "deadline",
    "timeout",
    "connection",
    "http_transport",
    "invalid_response",
    "response_limits",
    "reported_usage_outside_bound",
} | {
    "http_429:" + item
    for item in (
        "credit_balance_exhausted",
        "organization_spend_limit_exceeded",
        "project_spend_limit_exceeded",
        "api_key_spend_limit_exceeded",
        "organization_usage_limit_exceeded",
        "insufficient_quota",
        "rate_limit_exceeded",
        "rate_limit_error",
        "slow_down",
        "unknown",
    )
}


def read(path):
    if path.is_symlink() or path.stat().st_size > 32_768:
        raise ValueError("Unsafe artifact size or storage.")
    return json.loads(path.read_bytes())


def control_evidence(root):
    report = read(root / "pdf-controls.json")
    controls = {}
    expected = {
        "partial": {
            "code": "pdf_parser_failure",
            "class": "IncompleteSnapshotError",
            "retryable": True,
            "paragraph_receipt": False,
            "cache_files": [3, 2],
            "exit_code": 1,
        },
        "complete": {
            **IDS,
            "status": "representation_created",
            "matched_fixture_exit_code": 0,
            "cache_files": [6, 8],
            "exit_code": 0,
        },
    }
    for name, fields in expected.items():
        path = root / f"{name}-control.json"
        data = read(path)
        want = {**fields, "pdf_sha256": PDF_SHA, "tested_sha": BASE}
        digest = sha256(path.read_bytes()).hexdigest()
        if data != want or report.get(f"{name}_sha256") != digest:
            raise ValueError("Parser control record is missing or changed.")
        controls[name] = {"result": want, "sha256": digest}
    if report.get("nist_table") != "passed":
        raise ValueError("Missing independent table preflight.")
    return {**controls, "nist_table": "passed"}


def task_result(task, status):
    if task is None:
        if status in TASK_STATUSES | POSITIVE | {"occurrence_refused"}:
            raise ValueError("Missing task receipt.")
        return None
    keys = {
        "status",
        "manifest_id",
        "task_id",
        "model_run_id",
        "prompt_sha256",
        "schema_sha256",
        "rendered_input_sha256",
        "output_sha256",
        "selected_ranges",
        "rejected",
    }
    if set(task) != keys or task["status"] not in TASK_STATUSES:
        raise ValueError("Unknown task receipt.")
    if status in TASK_STATUSES and status != task["status"]:
        raise ValueError("Task status disagrees.")
    for key in ("manifest_id", "task_id", "model_run_id"):
        if not re.fullmatch(r"[a-z][a-z0-9_]{4,80}", task[key]):
            raise ValueError("Unrecognized task identity.")
    for key in ("prompt_sha256", "schema_sha256", "rendered_input_sha256", "output_sha256"):
        if (
            task[key] is None
            and key in {"rendered_input_sha256", "output_sha256"}
            and status not in POSITIVE
        ):
            continue
        if not re.fullmatch(SHA, task[key]):
            raise ValueError("Unrecognized task digest.")
    ranges = task["selected_ranges"]
    mappings = {
        "occurrence_selected": bool(ranges) and [1613, 1624] in ranges,
        "valid_omission": bool(ranges) and [1613, 1624] not in ranges,
        "occurrence_refused": not ranges,
    }
    if status in mappings and (task["status"] != "succeeded" or not mappings[status]):
        raise ValueError("Mapped outcome disagrees with the native receipt.")
    if (
        not isinstance(ranges, list)
        or len(ranges) > 1000
        or any(
            not isinstance(pair, list)
            or len(pair) != 2
            or any(type(p) is not int for p in pair)
            or not 1613 <= pair[0] < pair[1] <= 1798
            for pair in ranges
        )
        or type(task["rejected"]) is not int
        or not 0 <= task["rejected"] <= 4096
    ):
        raise ValueError("Unsafe occurrence report.")
    return {**task, "target_occurrence_selected": [1613, 1624] in ranges}


def measurement(root):
    observed = read(root / "capture" / "measurement.json")
    numeric = (
        "count_requests",
        "generation_requests",
        "completed",
        "inputs",
        "outputs",
        "outstanding_units",
    )
    if (
        set(observed)
        != {*numeric, "status", "source_bound", "phase", "category", "exact_input_count", "task"}
        or type(observed["source_bound"]) is not bool
        or (not observed["source_bound"] and any(observed[key] for key in numeric))
        or any(type(observed[key]) is not int or observed[key] < 0 for key in numeric)
        or not observed["completed"] <= observed["generation_requests"] <= 1
        or not observed["count_requests"] <= 12
        or observed["outstanding_units"] not in {0, CAP}
        or (
            observed["outstanding_units"]
            and (observed["generation_requests"] != 1 or observed["completed"])
        )
        or observed["status"] not in STATUSES
    ):
        raise ValueError("Unsafe measurement receipt.")
    count, status = observed["exact_input_count"], observed["status"]
    if observed["generation_requests"] == 1:
        if type(count) is not int or not 0 < count <= 16_384 - 2_048 - 256:
            raise ValueError("Missing exact admitted count.")
    elif count is not None:
        raise ValueError("Unexpected counted input.")
    if observed["completed"]:
        if observed["inputs"] > count + 256 or observed["outputs"] > 2_048:
            raise ValueError("Reported usage is outside admission.")
    elif observed["inputs"] or observed["outputs"]:
        raise ValueError("Usage lacks a completed receipt.")
    if status == "provider_failed":
        if (
            observed["phase"] not in {"token counting", "generation"}
            or observed["category"] not in CATEGORIES
        ):
            raise ValueError("Unknown provider classification.")
    elif observed["phase"] is not None or observed["category"] is not None:
        raise ValueError("Unexpected provider classification.")
    if status == "admission_denied" and any(observed[key] for key in numeric):
        raise ValueError("Denied admission has operations.")
    return {**observed, "task": task_result(observed["task"], status)}


def export(root, output, carrier, measure_outcome):
    if "OPENAI_API_KEY" in os.environ or not re.fullmatch(r"[0-9a-f]{40}", carrier):
        raise ValueError("Exporter requires an uncredentialed exact carrier.")
    try:
        controls = control_evidence(root)
    except (OSError, ValueError, KeyError, TypeError):
        controls = None
    try:
        observed = measurement(root)
    except (OSError, ValueError, KeyError, TypeError):
        observed = None
    result = {
        "record": "public_pdf_hp1_smoke",
        "status": observed["status"]
        if observed
        else (
            "measurement_skipped" if measure_outcome == "skipped" else "measurement_inconclusive"
        ),
        "tested_sha": BASE,
        "runner_sha": carrier,
        "model": "gpt-5.4-mini-2026-03-17",
        "service_tier": "default",
        "scope": "one_normal_hp1_mention_occurrence_proposal",
        "quote_evaluated": False,
        "specialists_used": [],
        "pinned_docling_revisions": {model: revision for model, _ref, revision, _count in PINS},
        "source_witness": {
            **IDS,
            "pdf_sha256": PDF_SHA,
            "node_id": "nod_99a452fa6cbc0e8cb774bd8e_0015",
            "text_view_id": "tvw_99a452fa6cbc0e8cb774bd8e_logical",
            "paragraph_range": [1613, 1798],
            "range": [1613, 1624],
            "text": "HealthyJoCo",
        }
        if observed and observed["source_bound"]
        else None,
        "controls": controls,
        "measurement": observed,
        "actual_billed_usd": None,
        "outstanding_usd": None if observed is None else observed["outstanding_units"] / USD,
        "prior_hold_usd": 2.5,
        "single_activation_max_usd": CAP / USD,
        "booked_max_if_activated_usd": (250_000_000 + CAP) / USD,
        "separate_reserved_usd": 2,
    }
    temporary = output.with_suffix(".tmp")
    temporary.write_text(json.dumps(result, sort_keys=True) + "\n", encoding="utf-8")
    temporary.replace(output)
    return result


if __name__ == "__main__":
    export(
        Path(sys.argv[1]),
        Path(sys.argv[2]),
        os.environ["GITHUB_SHA"],
        os.environ["MEASUREMENT_OUTCOME"],
    )
