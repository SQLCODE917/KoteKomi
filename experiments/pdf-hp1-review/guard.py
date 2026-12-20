"""Keyless check of the one approved transition before accessing any credential."""

import json
import os
import re
import subprocess
import sys
from pathlib import Path

from binding import BASE

CORRECTION = "0383443a86b54dbd62a37aad123dd412ae4b3604"
REPO = "SQLCODE917/KoteKomi"
REF = "refs/heads/probe/pdf-hp1-key-rotation-2026-12-20"
ACTIVE = ".github/workflows/paid-pdf-hp1-corrected.yml"
TEMPLATE = "experiments/pdf-hp1-review/paid-workflow.yml.in"
MARKER = b"@REVIEWED_PARENT@"


def git(root, *args):
    return subprocess.check_output(("git", "-C", str(root), *args), stderr=subprocess.DEVNULL)


def verify(tested, carrier, environment):
    head, parent = environment["GITHUB_SHA"], environment["REVIEWED_PARENT"]
    event = json.loads(Path(environment["GITHUB_EVENT_PATH"]).read_bytes())
    if (
        "OPENAI_API_KEY" in environment
        or any(not re.fullmatch(r"[a-f0-9]{40}", sha) for sha in (head, parent))
        or head == parent
        or environment["GITHUB_REPOSITORY"] != REPO
        or environment["GITHUB_REF"] != REF
        or environment["GITHUB_EVENT_NAME"] != "push"
        or environment["GITHUB_RUN_ATTEMPT"] != "1"
        or (event["ref"], event["before"], event["after"]) != (REF, parent, head)
        or any(event[x] is not False for x in ("created", "deleted", "forced"))
    ):
        raise ValueError("transition_event")
    if (
        git(tested, "rev-parse", "HEAD").decode().strip() != BASE
        or git(tested, "status", "--porcelain")
        or git(carrier, "rev-parse", "HEAD").decode().strip() != head
        or git(carrier, "status", "--porcelain")
        or git(carrier, "show", "-s", "--format=%P", parent).decode().split() != [CORRECTION]
        or git(carrier, "show", "-s", "--format=%P", head).decode().split() != [parent]
        or git(carrier, "diff", "--name-status", "--no-renames", parent, head)
        != f"A\t{ACTIVE}\n".encode()
    ):
        raise ValueError("checkout_or_tree")
    template = git(carrier, "show", f"{parent}:{TEMPLATE}")
    if template.count(MARKER) != 1 or git(carrier, "show", f"{head}:{ACTIVE}") != template.replace(
        MARKER, parent.encode()
    ):
        raise ValueError("workflow_bytes")


if __name__ == "__main__":
    try:
        verify(Path(sys.argv[1]), Path(sys.argv[2]), os.environ)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError):
        raise SystemExit("activation_admission_refused") from None
