"""Summarize real test exits and classify where the selected expected result first disappears."""

import hashlib
import json
import sys
from pathlib import Path

from fixtures import PUBLIC

HEADING = "KoteKomi Mixed PDF Fixture - Page 3"
TABLE_PAGES = {2, 3, 4}
EXPECTED_COMMITS = {
    "baseline": "60120bcbf22a3f74312c322452406f6a96e734db",
    "adoption": "3db46366f0418fa2090841d9ed370350b15de13f",
}


def load(path):
    return json.loads(path.read_text(encoding="utf-8"))


def digest(item):
    return hashlib.sha256(json.dumps(item, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def contains_heading(parts):
    return HEADING in " ".join(" ".join(parts).split())


def table_layout_pages(layout, field):
    return sorted(
        int(page)
        for page, data in layout.items()
        if any(c["label"] in {"table", "document_index"} for c in data.get(field, []))
    )


def heading_checkpoints(trace):
    layout = trace["layout"].get("3", {})
    return {
        "decoded": contains_heading([c["text"] for c in trace["decoder"].get("3", [])]),
        "assigned_clusters": contains_heading(
            [text for cluster in layout.get("assigned", []) for text in cluster["cells"]]
        ),
        "native_document": contains_heading(
            [item.get("text") or "" for item in trace["native_items"]
             if any(p["page"] == 3 for p in item.get("provenance", []))]
        ),
        "final_representation": HEADING in trace.get("final", {}).get("logical", ""),
    }


def table_checkpoints(trace):
    raw = table_layout_pages(trace["layout"], "raw")
    assigned = table_layout_pages(trace["layout"], "assigned")
    grids = sorted({p for table in trace["native_tables"] if table["cells"] for p in table["pages"]})
    continuation = [[2], [3], [4]] in trace.get("final", {}).get("continuations", [])
    return {
        "raw_table_detections": TABLE_PAGES.issubset(raw),
        "assigned_table_clusters": TABLE_PAGES.issubset(assigned),
        "native_table_grids": TABLE_PAGES.issubset(grids),
        "final_continuation": continuation,
    }


def collect(root, side, fixture, problems):
    case = root / side / fixture
    try:
        profile = load(root / side / "profile.json")
        if profile["commit"] != EXPECTED_COMMITS[side]:
            raise ValueError("unexpected checkout commit")
        if profile["source"][fixture]["sha256"] != PUBLIC[fixture][1]:
            raise ValueError("unexpected source identity")
        status = int((case / "pytest.exit").read_text(encoding="utf-8"))
        traces = [(f.name, load(f)) for f in sorted(case.glob("trace-*.json"))]
        if not traces or list(case.glob("observer-init-*.json")):
            raise ValueError("no valid native trace or an observer initialization error")
        for _, trace in traces:
            if trace["source_sha256"] != PUBLIC[fixture][1] or trace["fixture"] != fixture:
                raise ValueError("trace is outside the fixture allowlist")
            if trace["observation_errors"] or trace["schema_version"] != 1:
                raise ValueError("incomplete observer trace")
        selected_name, selected = traces[0]
        return status, selected_name, selected, len(traces)
    except (OSError, ValueError, KeyError, TypeError) as exc:
        problems.append({"profile": side, "fixture": fixture, "error": str(exc)})
        return None


def characterize(fixture, baseline, adoption):
    check = heading_checkpoints if fixture == "mixed" else table_checkpoints
    base_points, new_points = check(baseline), check(adoption)
    final = next(reversed(base_points))
    if not base_points[final] or new_points[final]:
        first = None
    elif not baseline["working_sha256"] or not adoption["working_sha256"]:
        first = "working_source_unavailable"
    elif baseline["working_sha256"] != adoption["working_sha256"]:
        first = "working_source_identity_changed"
    else:
        first = next((stage for stage in base_points if base_points[stage] and not new_points[stage]), None)
    return {
        "baseline_expected": base_points,
        "adoption_expected": new_points,
        "first_missing_observed_boundary": first,
        "different_stage_content": [key for key in ("decoder", "raster", "layout", "native_items", "native_tables")
                                    if digest(baseline[key]) != digest(adoption[key])],
        "baseline_native_grid_signatures": grid_signatures(baseline),
        "adoption_native_grid_signatures": grid_signatures(adoption),
    }


def grid_signatures(trace):
    return [
        {
            "pages": table["pages"], "rows": table["rows"], "columns": table["columns"],
            "first_row_or_header": [cell["text"] for cell in table["cells"] if cell["row"] == 0 or cell["header"]],
        }
        for table in trace["native_tables"]
    ]


def main():
    root = Path(sys.argv[1])
    root.mkdir(parents=True, exist_ok=True)
    cases, problems = {}, []
    for fixture in PUBLIC:
        base = collect(root, "baseline", fixture, problems)
        new = collect(root, "adoption", fixture, problems)
        details = {}
        for name, result in (("baseline", base), ("adoption", new)):
            if result is not None:
                details[name] = {"pytest_exit": result[0], "trace": result[1], "trace_count": result[3]}
        if base is not None and new is not None:
            details.update(characterize(fixture, base[2], new[2]))
        cases[fixture] = details
    result = {"schema_version": 1, "cases": cases, "incomplete": problems}
    (root / "comparison.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    for fixture, case in cases.items():
        print(f"{fixture}: baseline={case.get('baseline', {}).get('pytest_exit')}, "
              f"adoption={case.get('adoption', {}).get('pytest_exit')}, "
              f"first missing observed boundary={case.get('first_missing_observed_boundary')}")
    if problems:
        print("Incomplete diagnostic evidence; see comparison.json", file=sys.stderr)
        return 2
    return int(any(v[side]["pytest_exit"] != 0 for v in cases.values() for side in EXPECTED_COMMITS))


if __name__ == "__main__":
    raise SystemExit(main())
