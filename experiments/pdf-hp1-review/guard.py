"""Uncredentialed verification of one exact reviewed Git transition."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

BASE = "82b8d63c0dc30e975ba42a09149285dfdce8b301"
REF = "refs/heads/probe/pdf-hp1-2026-12-19"
WORKFLOW = ".github/workflows/paid-pdf-hp1.yml"
DIRECTORY = "experiments/pdf-hp1-review"
TEMPLATE = f"{DIRECTORY}/workflow.yml.in"
MARKER = b"@REVIEWED_PARENT@"
SUPPORT = {"controls.py", "export.py", "guard.py", "test_handoff.py", "workflow.yml.in"}


def git(root, *args):
    return subprocess.check_output(("git", "-C", str(root), *args), stderr=subprocess.DEVNULL)


def check(checkout, carrier, parent, head, event, repo, ref, name, attempt):
    if (
        "OPENAI_API_KEY" in os.environ
        or (repo, ref, name, attempt) != ("SQLCODE917/KoteKomi", REF, "push", "1")
        or any(not re.fullmatch(r"[0-9a-f]{40}", sha) for sha in (parent, head))
        or parent == head
        or (event.get("ref"), event.get("before"), event.get("after")) != (REF, parent, head)
        or any(event.get(flag) is not False for flag in ("created", "deleted", "forced"))
    ):
        raise ValueError("Unexpected push admission context.")
    if (
        git(checkout, "rev-parse", "HEAD").decode().strip() != BASE
        or git(checkout, "status", "--porcelain", "--untracked-files=no")
        or git(carrier, "rev-parse", "HEAD").decode().strip() != head
        or git(carrier, "status", "--porcelain", "--untracked-files=no")
        or git(carrier, "show", "-s", "--format=%P", parent).decode().split() != [BASE]
        or git(carrier, "show", "-s", "--format=%P", head).decode().split() != [parent]
        or git(carrier, "diff", "--name-status", "--no-renames", parent, head)
        != f"A\t{WORKFLOW}\n".encode()
        or set(
            git(carrier, "diff", "--name-status", "--no-renames", BASE, parent)
            .decode()
            .splitlines()
        )
        != {f"A\t{DIRECTORY}/{file}" for file in SUPPORT}
    ):
        raise ValueError("Unexpected checkout or Git transition.")
    template = git(carrier, "show", f"{parent}:{TEMPLATE}")
    if template.count(MARKER) != 1 or git(
        carrier, "show", f"{head}:{WORKFLOW}"
    ) != template.replace(MARKER, parent.encode()):
        raise ValueError("Activated workflow differs from the reviewed template.")


def main():
    try:
        check(
            Path(sys.argv[1]),
            Path(sys.argv[2]),
            os.environ["REVIEWED_PARENT"],
            os.environ["GITHUB_SHA"],
            json.loads(Path(os.environ["GITHUB_EVENT_PATH"]).read_bytes()),
            os.environ["GITHUB_REPOSITORY"],
            os.environ["GITHUB_REF"],
            os.environ["GITHUB_EVENT_NAME"],
            os.environ["GITHUB_RUN_ATTEMPT"],
        )
    except (OSError, ValueError, KeyError, subprocess.SubprocessError):
        raise SystemExit("Reviewed one-shot admission refused.") from None
    with Path(os.environ["GITHUB_OUTPUT"]).open("a", encoding="utf-8") as out:
        out.write("authorized=true\n")


if __name__ == "__main__":
    main()
