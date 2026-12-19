"""Offline admission checks for the proposed one-shot baseline."""

from __future__ import annotations

import json
import os
import re
import subprocess
from pathlib import Path

BASE = "05948b3cfa354c4009eb10650007f23c8f75179f"
CHECKPOINT_BASE = "1dc4bc8374a90179c345f07856c7cd92f488f1da"
CHECKPOINT_PATHS = [
    f"M\t{path}"
    for path in (
        "experiments/daytime-baseline/export_evidence.py",
        "experiments/daytime-baseline/guard.py",
        "experiments/daytime-baseline/test_split.py",
        "experiments/daytime-baseline/workflow.yml.in",
    )
]
REPOSITORY = "SQLCODE917/KoteKomi"
REF = "refs/heads/refactor/ingestion-2026-12-19-daytime"
WORKFLOW = ".github/workflows/daytime-public-pdf.yml"
TEMPLATE = "experiments/daytime-baseline/workflow.yml.in"
MARKER = b"@REVIEWED_PARENT@"
USD = 100_000_000


def reservation_limit(prior_bound: int | None) -> int:
    # Carry the entire booking for Actions run 50492907239.
    if type(prior_bound) is not int or prior_bound != USD:
        raise ValueError("The original one-dollar baseline booking must be retained.")
    return min(150_000_000 - prior_bound, 5 * USD - prior_bound - 150_000_000 - 2 * USD)


def authorized_transition(
    *,
    repository: str,
    ref: str,
    event_name: str,
    attempt: str,
    event: dict,
    reviewed_parent: str,
    head: str,
    parents: list[str],
    checkpoint_parents: list[str],
    checkpoint_paths: list[str],
    changed: list[str],
    reviewed_template: bytes,
    head_workflow: bytes,
) -> bool:
    return (
        repository == REPOSITORY
        and ref == REF
        and event_name == "push"
        and attempt == "1"
        and all(re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (reviewed_parent, head))
        and reviewed_parent != head
        and event.get("ref") == REF
        and event.get("before") == reviewed_parent
        and event.get("after") == head
        and all(event.get(flag) is False for flag in ("forced", "created", "deleted"))
        and parents == [reviewed_parent]
        and checkpoint_parents == [CHECKPOINT_BASE]
        and checkpoint_paths == CHECKPOINT_PATHS
        and changed == [f"M\t{WORKFLOW}"]
        and reviewed_template.count(MARKER) == 1
        and head_workflow == reviewed_template.replace(MARKER, reviewed_parent.encode("ascii"))
    )


def git(root: Path, *arguments: str) -> bytes:
    return subprocess.check_output(("git", "-C", str(root), *arguments))


def verify_baseline(root: Path) -> None:
    if git(root, "rev-parse", "HEAD").decode().strip() != BASE or git(
        root, "status", "--porcelain", "--untracked-files=no"
    ):
        raise ValueError("The baseline checkout must be the exact clean adopted SHA.")


def main() -> None:
    # This step is deliberately uncredentialed.
    if "OPENAI_API_KEY" in os.environ:
        raise SystemExit("Unexpected credential before admission.")
    parent = os.environ["REVIEWED_PARENT"]
    if not re.fullmatch(r"[0-9a-f]{40}", parent):
        raise SystemExit("No reviewed activation parent.")
    carrier = Path.cwd()
    head = os.environ["GITHUB_SHA"]
    event = json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes())
    if git(carrier, "rev-parse", "HEAD").decode().strip() != head or not authorized_transition(
        repository=os.environ["GITHUB_REPOSITORY"],
        ref=os.environ["GITHUB_REF"],
        event_name=os.environ["GITHUB_EVENT_NAME"],
        attempt=os.environ["GITHUB_RUN_ATTEMPT"],
        event=event,
        reviewed_parent=parent,
        head=head,
        parents=git(carrier, "show", "-s", "--format=%P", "HEAD").decode().split(),
        checkpoint_parents=git(carrier, "show", "-s", "--format=%P", parent).decode().split(),
        checkpoint_paths=git(
            carrier, "diff", "--name-status", "--no-renames", CHECKPOINT_BASE, parent
        )
        .decode()
        .splitlines(),
        changed=git(carrier, "diff", "--name-status", "--no-renames", parent, head)
        .decode()
        .splitlines(),
        reviewed_template=git(carrier, "show", f"{parent}:{TEMPLATE}"),
        head_workflow=git(carrier, "show", f"{head}:{WORKFLOW}"),
    ):
        raise SystemExit("The selected push is not the reviewed activation.")
    verify_baseline(Path(os.environ["BASELINE_ROOT"]))
    reservation_limit(int(os.environ["PRIOR_BOUND_UNITS"]))
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as outputs:
        outputs.write("authorized=true\n")


if __name__ == "__main__":
    main()
