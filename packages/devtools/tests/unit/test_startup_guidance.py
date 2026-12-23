"""Regression for the current backlog destination in the root startup guide."""

import re
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[4]


def test_startup_guidance_points_to_the_current_ordered_backlog() -> None:
    guidance = (REPO_ROOT / "AGENTS.md").read_text(encoding="utf-8")
    # Check the named operational link. Historical evidence can link to older issues.
    destinations = re.findall(r"\[the ordered intelligence ledger backlog\]\(([^)\n]+)\)", guidance)
    # Update this expectation alongside the operational link when the backlog moves.
    assert destinations == ["https://github.com/SQLCODE917/KoteKomi/issues/67"]
