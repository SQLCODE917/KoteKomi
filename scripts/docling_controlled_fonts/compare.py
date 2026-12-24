"""Classify the hosted font A/B using prior-run receipts."""

from __future__ import annotations

import json
import sys
from pathlib import Path

CHECKS = {
    "mixed": {
        "ordinary_file": "LiberationSans-Regular.ttf",
        "ordinary_font_sha256": "4659bc0c58c5028dd488ec928d41d9265db43d9b669fc14ca8b0832daca7b144",
        "isolated_file": "DejaVuSans.ttf",
        "isolated_font_sha256": "ae7b7855e115a5966d8b1b3f80f254ccc117ec86f9965e202ee2940453837280",
        "isolated_raster": "feb02d77b96444ab52e47931428e96fbc3b560559cf2c3cf2ad803251f42805b",
        "decode_sha256": "9a598476b6759f6ee11731a8561e73a4ab837b800e1b261132cfdee7fb75a2a5",
        "drawing_sha256": "13f2f5510d2579f0d8c8f9c36b19537cb39863437d47111d2dde45803c88982e",
        "pdf_name": "/Helvetica",
        "failure_markers": ("AssertionError", "assert expected in logical_view.text"),
    },
    "nist": {
        "ordinary_file": "LiberationSerif-Regular.ttf",
        "ordinary_font_sha256": "705903ae1382f0150f115d6f10a30f5b2f3d6ade649c474afe6366c39174fb65",
        "isolated_file": "DejaVuSerif.ttf",
        "isolated_font_sha256": "8f2c103bfa3fd5de71f1b92b18f21906b5a26871fb7e19a9a4c9af539c3cc7ab",
        "isolated_raster": "a5b25e96b1b2aba9a32058ed3238baf8eca4f31a0be5f764d7abf995c182e42a",
        "decode_sha256": "85fa3b110dc185b87ac0e92d0a843ee3cdeac2f2d1fb51941e7025d71519c459",
        "drawing_sha256": "d4ba8fd2f596d6c635a43fd72d51bcb35a9dd6070b099f6ed3cbaad323d953d8",
        "pdf_name": "/TimesNewRomanPSMT",
        "failure_markers": ("StopIteration", "len(table.fragment_ids) == 3"),
    },
}
FIXED = (
    "adoption_revision",
    "source_sha256",
    "working_sha256",
    "python_version",
    "packages",
    "backend",
    "native_sha256",
    "physical_page",
    "decoder",
    "drawing_sha256",
    "drawing_instruction_count",
    "decoded_sha256",
    "decoded_line_count",
    "pdf_font_resources",
    "embedded_faces",
    "fallback_override_present",
)
ASSETS = "a6a027b790ef6a9acc1b31c39c75103e0a5229feacc0e509da31552fc6c2ced8"
NATIVE = "ae5723d957a9b40fd36f6f9514245a65ed7c8e6bca1f09290ccdabc5a0a92ed9"


def render_identity(row: dict) -> dict:
    return {key: value for key, value in row["render"].items() if key != "rgb_sha256"}


def selected_font(row: dict, spec: dict, arm: str) -> bool:
    return (
        row["resolved_fonts"]
        == [
            {
                "pdf_name": spec["pdf_name"],
                "file": spec[f"{arm}_file"],
                "origin": "system",
                "face_index": 0,
                "sha256": spec[f"{arm}_font_sha256"],
            }
        ]
        and not row["fallback_logged"]
        and not any(row["fallback_override_present"].values())
    )


def compare(directory: Path, fixture: str) -> dict:
    spec = CHECKS[fixture]
    ordinary, isolated = (
        json.loads((directory / arm / "fonts" / f"{fixture}.json").read_bytes())
        for arm in ("ordinary", "isolated")
    )
    before = ordinary["render"]["rgb_sha256"]
    after = isolated["render"]["rgb_sha256"]
    statuses = {
        arm: int((directory / arm / f"{fixture}-pytest.exit").read_text())
        for arm in ("ordinary", "isolated")
    }
    failure_log = (directory / "ordinary" / f"{fixture}-pytest.log").read_text(errors="replace")
    result = {
        "fixture": fixture,
        "fixed_inputs_match": all(ordinary[key] == isolated[key] for key in FIXED)
        and render_identity(ordinary) == render_identity(isolated)
        and ordinary["native_sha256"] == NATIVE
        and ordinary["drawing_sha256"] == spec["drawing_sha256"]
        and ordinary["decoded_sha256"] == spec["decode_sha256"],
        "ordinary_font_matches_hosted": selected_font(ordinary, spec, "ordinary"),
        "isolated_font_matches_local": selected_font(isolated, spec, "isolated"),
        "raster_changed_to_local_passing": before != after and after == spec["isolated_raster"],
        "ordinary_expected_failure": statuses["ordinary"] == 1
        and all(marker in failure_log for marker in spec["failure_markers"]),
        "isolated_passed": statuses["isolated"] == 0,
        "pytest_exit": statuses,
        "raster_sha256": {"ordinary": before, "isolated": after},
    }
    result["qualified"] = all(value for value in result.values() if isinstance(value, bool))
    return result


def main(directory: Path) -> int:
    directory.mkdir(parents=True, exist_ok=True)
    results = []
    for fixture in CHECKS:
        try:
            results.append(compare(directory, fixture))
        except (OSError, KeyError, ValueError) as error:
            results.append({"fixture": fixture, "qualified": False, "error": type(error).__name__})
    asset_verification = {
        arm: (
            (directory / f"{arm}-driver.exit").is_file()
            and (directory / f"{arm}-driver.exit").read_text().strip() == "0"
            and (directory / f"{arm}-driver.log").is_file()
            and f"Docling snapshots verified (manifest SHA-256 {ASSETS})"
            in (directory / f"{arm}-driver.log").read_text(errors="replace")
        )
        for arm in ("ordinary", "isolated")
    }
    qualified = all(row["qualified"] for row in results) and all(asset_verification.values())
    report = {"qualified": qualified, "asset_verification": asset_verification, "fixtures": results}
    contents = json.dumps(report, indent=2, sort_keys=True)
    (directory / "comparison.json").write_text(contents + "\n", encoding="utf-8")
    print(contents)
    return 0 if qualified else 1


if __name__ == "__main__":
    raise SystemExit(main(Path(sys.argv[1])))
