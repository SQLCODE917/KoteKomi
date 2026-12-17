"""Check the single workflow-only transition before allowing any key binding."""

import json
import os
import re
import subprocess
from pathlib import Path

BRANCH = "experiment/ledger-47-pr53-fresh-pdf"
BASE = "a1d7f9aa2933819bab13c6995e27cb004f60fa13"
WORKFLOW = ".github/workflows/ledger-experiment.yml"


def permitted(
    *,
    repository: str,
    ref: str,
    event: str,
    attempt: str,
    forced: bool,
    before: str,
    expected: str,
    parents: list[str],
    checkpoint_parents: list[str],
    paths: list[str],
) -> bool:
    return (
        repository == "SQLCODE917/KoteKomi"
        and ref == f"refs/heads/{BRANCH}"
        and event == "push"
        and attempt == "1"
        and forced is False
        and re.fullmatch("[0-9a-f]{40}", expected) is not None
        and before == expected
        and parents == [expected]
        and checkpoint_parents == [BASE]
        and paths == [WORKFLOW]
    )


def git(*args: str) -> str:
    return subprocess.check_output(["git", *args], text=True).strip()


if __name__ == "__main__":
    env = os.environ
    payload = json.loads(Path(env["GITHUB_EVENT_PATH"]).read_text())
    if git("rev-parse", "HEAD") != env["GITHUB_SHA"] or not permitted(
        repository=env["GITHUB_REPOSITORY"],
        ref=env["GITHUB_REF"],
        event=env["GITHUB_EVENT_NAME"],
        attempt=env["GITHUB_RUN_ATTEMPT"],
        forced=payload["forced"],
        before=payload["before"],
        expected=env["EXPECTED_PARENT"],
        parents=git("show", "-s", "--format=%P", "HEAD").split(),
        checkpoint_parents=git("show", "-s", "--format=%P", "HEAD^").split(),
        paths=git("diff", "--name-only", "HEAD^", "HEAD").splitlines(),
    ):
        raise SystemExit("Not the approved release transition.")
