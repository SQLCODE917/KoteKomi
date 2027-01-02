"""CI verification contract regression.

The shard plan in `scripts/verify.sh` partitions the complete pytest collection
that `testpaths` in `pyproject.toml` declares. Every node ID runs in exactly one
shard, and the smoke selection only overlaps shards on purpose.

The entry point keeps `./scripts/verify.sh` as the full local gate. Dispatch
regressions stub `uv` and `git` to prove that the no-argument invocation,
explicit `full`, and pytest-argument pass-through all reach the full gate.

The CI matrix in `.github/workflows/ci.yml` must match that plan. The aggregate
`verify` result must fail closed when a required job is missing, red, cancelled,
skipped, or unknown.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import cast

REPO_ROOT = Path(__file__).resolve().parents[4]
VERIFY_SCRIPT = REPO_ROOT / "scripts" / "verify.sh"
WORKFLOW = REPO_ROOT / ".github" / "workflows" / "ci.yml"
STUB_COMMANDS = ("uv", "git", "qpdf", "pdftotext")
BROWSER_CHECK = "uv run python -B -m packages.pipelines.tests.browser.run_review_browser"
COLLECTION_ARGUMENTS = (
    "-o",
    "addopts=",
    "--collect-only",
    "--import-mode=importlib",
    "-q",
    "-p",
    "no:cacheprovider",
)
# pytest arguments that would change the selection and let a shard stay green
# while skipping tests that earlier jobs ran.
FORBIDDEN_SELECTION_ARGUMENTS = (
    "-k",
    "-m",
    "--ignore",
    "--ignore-glob",
    "--deselect",
    "--last-failed",
    "--failed-first",
    "--lf",
    "--ff",
    "--stepwise",
    "--sw",
    "--sw-skip",
    "--stepwise-skip",
    "--collect-only",
)
PDF_TOOL_PACKAGES = ("packages/adapters/tests", "packages/pipelines/tests")
_COLLECTION_CACHE: dict[tuple[str, ...], frozenset[str]] = {}

type JsonObject = dict[str, object]


def _run(argv: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(argv, cwd=REPO_ROOT, capture_output=True, text=True, check=False)


def _verify(*arguments: str) -> subprocess.CompletedProcess[str]:
    return _run(["bash", str(VERIFY_SCRIPT), *arguments])


def _stub_executable(directory: Path, name: str) -> None:
    path = directory / name
    path.write_text(
        "#!/bin/sh\n"
        'name="${0##*/}"\n'
        'printf "%s" "$name" >> "$KOTEKOMI_STUB_LOG"\n'
        'for argument in "$@"; do printf " %s" "$argument" >> "$KOTEKOMI_STUB_LOG"; done\n'
        'printf "\\n" >> "$KOTEKOMI_STUB_LOG"\n',
        encoding="utf-8",
    )
    path.chmod(0o755)


def _dispatch_calls(tmp_path: Path, *arguments: str) -> list[str]:
    stub_directory = tmp_path / "stub"
    stub_directory.mkdir(parents=True)
    for name in STUB_COMMANDS:
        _stub_executable(stub_directory, name)

    log = tmp_path / "stub.log"
    log.write_text("", encoding="utf-8")
    environment = {
        **os.environ,
        "PATH": f"{stub_directory}{os.pathsep}{os.environ.get('PATH', '')}",
        "KOTEKOMI_STUB_LOG": str(log),
    }
    completed = subprocess.run(
        ["bash", str(VERIFY_SCRIPT), *arguments],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
        env=environment,
    )
    assert completed.returncode == 0, completed.stderr
    return [line for line in log.read_text(encoding="utf-8").splitlines() if line]


def _pytest_call(*arguments: str) -> str:
    return " ".join(("uv", "run", "pytest", *arguments))


def _collect_node_ids(*paths: str) -> frozenset[str]:
    key = tuple(paths)
    cached = _COLLECTION_CACHE.get(key)
    if cached is not None:
        return cached

    completed = _run([sys.executable, "-m", "pytest", *COLLECTION_ARGUMENTS, *paths])
    assert completed.returncode == 0, completed.stderr
    node_ids = frozenset(line.strip() for line in completed.stdout.splitlines() if "::" in line)
    assert node_ids, f"pytest collected no node IDs for {paths or ('testpaths',)}"
    _COLLECTION_CACHE[key] = node_ids
    return node_ids


def _shard_plan() -> JsonObject:
    completed = _verify("shard-plan")
    assert completed.returncode == 0, completed.stderr
    parsed: object = json.loads(completed.stdout)
    assert isinstance(parsed, dict)
    return cast(JsonObject, parsed)


def _plan_entry(plan: JsonObject, key: str) -> JsonObject:
    value = plan[key]
    assert isinstance(value, dict), f"{key} must be a plan object"
    return cast(JsonObject, value)


def _plan_shards(plan: JsonObject) -> list[JsonObject]:
    value = plan["shards"]
    assert isinstance(value, list), "shards must be a list"
    shards: list[JsonObject] = []
    for entry in cast(list[object], value):
        assert isinstance(entry, dict), "each shard must be a plan object"
        shards.append(cast(JsonObject, entry))
    return shards


def _string_list(entry: JsonObject, key: str) -> list[str]:
    value = entry[key]
    assert isinstance(value, list) and value, f"{key} must be a non-empty list"
    items: list[str] = []
    for item in cast(list[object], value):
        assert isinstance(item, str) and item, f"{key} entries must be strings"
        items.append(item)
    return items


def _string(entry: JsonObject, key: str) -> str:
    value = entry[key]
    assert isinstance(value, str) and value, f"{key} must be a non-empty string"
    return value


def _shard_paths(shard: JsonObject) -> list[str]:
    return _string_list(shard, "paths")


def _shard_excludes(shard: JsonObject) -> list[str]:
    value = shard["excludes"]
    assert isinstance(value, list), "excludes must be a list"
    excludes: list[str] = []
    for item in cast(list[object], value):
        assert isinstance(item, str) and item, "excludes entries must be strings"
        excludes.append(item)
    return excludes


def _selection_arguments(shard: JsonObject) -> list[str]:
    return [
        *_shard_paths(shard),
        *(f"--ignore={path}" for path in _shard_excludes(shard)),
    ]


def _shard_arguments(shard: JsonObject) -> list[str]:
    return _string_list(shard, "pytest_arguments")


def _is_forbidden_selection_argument(argument: str) -> bool:
    for flag in FORBIDDEN_SELECTION_ARGUMENTS:
        if argument == flag or argument.startswith(f"{flag}="):
            return True
        if len(flag) == 2 and argument.startswith(flag):
            return True
    return False


def _job_block(workflow: str, job: str) -> str:
    marker = f"\n  {job}:\n"
    start = workflow.find(marker)
    assert start != -1, f"workflow must declare the {job} job"
    body = workflow[start + len(marker) :]
    next_job = re.search(r"\n  [a-z_]+:\n", body)
    return body if next_job is None else body[: next_job.start()]


def _matrix_shard_names(workflow: str) -> list[str]:
    matches = re.findall(r"^\s+shard: \[([^\]]*)\]$", workflow, flags=re.MULTILINE)
    assert len(matches) == 1, "workflow must declare exactly one shard matrix list"
    names = [name.strip() for name in matches[0].split(",")]
    assert all(names), "the shard matrix list must contain names"
    return names


def test_shard_plan_covers_the_complete_pytest_collection_exactly_once() -> None:
    plan = _shard_plan()
    assert plan["schema_version"] == 1

    shards = _plan_shards(plan)
    assert len(shards) >= 2, "the full gate must run at least two shards"
    names = [_string(shard, "name") for shard in shards]
    assert len(set(names)) == len(names), "shard names must be unique"

    baseline = _collect_node_ids()
    covered: set[str] = set()

    for shard in shards:
        collected = _collect_node_ids(*_selection_arguments(shard))
        repeated = covered.intersection(collected)
        assert not repeated, (
            f"shard {names} repeats node IDs that another shard already collects: "
            f"{sorted(repeated)[:3]}"
        )
        covered.update(collected)

    missing = baseline.difference(covered)
    unexpected = covered.difference(baseline)
    assert not missing, f"shards omit {len(missing)} collected node IDs: {sorted(missing)[:3]}"
    assert not unexpected, (
        f"shards collect {len(unexpected)} node IDs outside testpaths: {sorted(unexpected)[:3]}"
    )

    for shard in shards:
        for excluded in _shard_excludes(shard):
            owners = [_string(other, "name") for other in shards if excluded in _shard_paths(other)]
            assert len(owners) == 1, (
                f"{excluded} must be selected by exactly one other shard; found {owners}"
            )


def test_shard_arguments_add_no_selection_filter() -> None:
    plan = _shard_plan()
    entries = [_plan_entry(plan, "smoke"), *_plan_shards(plan)]

    for entry in entries:
        name = _string(entry, "name") if "name" in entry else "smoke"
        expected = _selection_arguments(entry) if "excludes" in entry else _shard_paths(entry)
        arguments = _shard_arguments(entry)

        assert arguments[-len(expected) :] == expected, (
            f"{name} must pass the declared selection unchanged and last"
        )
        for argument in arguments[: -len(expected)]:
            assert not _is_forbidden_selection_argument(argument), (
                f"{name} must not narrow the selection with {argument}"
            )


def test_smoke_selection_is_a_tool_free_subset_of_the_baseline() -> None:
    plan = _shard_plan()
    smoke = _plan_entry(plan, "smoke")
    smoke_paths = _shard_paths(smoke)

    baseline = _collect_node_ids()
    visited = _collect_node_ids(*smoke_paths)
    assert visited.issubset(baseline), "smoke must select tests from the baseline collection"

    for smoke_path in smoke_paths:
        for pdf_package in PDF_TOOL_PACKAGES:
            assert not (smoke_path == pdf_package or smoke_path.startswith(f"{pdf_package}/")), (
                f"smoke path {smoke_path} needs PDF tooling; the fast job installs none"
            )

    shard_paths = [path for shard in _plan_shards(plan) for path in _shard_paths(shard)]
    for smoke_path in smoke_paths:
        assert any(
            smoke_path == shard_path or smoke_path.startswith(f"{shard_path}/")
            for shard_path in shard_paths
        ), f"smoke path {smoke_path} must overlap a shard"


def test_ci_matrix_and_aggregate_gate_match_the_shard_plan() -> None:
    workflow = WORKFLOW.read_text(encoding="utf-8")
    plan_names = [_string(shard, "name") for shard in _plan_shards(_shard_plan())]

    assert _matrix_shard_names(workflow) == plan_names, (
        "the CI shard matrix must list exactly the planned shards"
    )

    fast_job = _job_block(workflow, "fast")
    assert (
        "- name: Check Intelligence Viewer compatibility and repository types\n"
        "        run: ./scripts/verify.sh typecheck" in fast_job
    )
    assert "run: ./scripts/verify.sh fast-smoke" in fast_job
    assert "apt-get" not in fast_job, "the fast job must not install PDF tools"
    assert "ci_pdf_tools.sh" not in fast_job
    assert "ci_docling_assets.py" not in fast_job, "the fast job needs no model snapshots"

    shard_job = _job_block(workflow, "shard")
    assert './scripts/verify.sh shard "${{ matrix.shard }}"' in shard_job
    assert "steps.shard_plan.outputs.needs_pdf_tools == 'true'" in shard_job, (
        "the workflow installs PDF tools only when the shard plan declares them"
    )
    assert "./scripts/ci_pdf_tools.sh" in shard_job
    assert "ci_docling_assets.py" in shard_job
    assert "unshare --net" in shard_job
    assert (
        "- name: Run the pytest shard without PDF tooling\n"
        "        if: steps.shard_plan.outputs.needs_pdf_tools == 'false'\n"
        '        run: ./scripts/verify.sh shard "${{ matrix.shard }}"'
    ) in shard_job

    browser_job = _job_block(workflow, "browser")
    assert "actions/setup-node@v4" in browser_job
    assert 'node-version: "24.22.0"' in browser_job
    assert "npm ci --prefix packages/pipelines/tests/browser" in browser_job
    assert "node_modules/.bin/playwright install --with-deps chromium" in browser_job
    assert "./scripts/ci_pdf_tools.sh" in browser_job
    assert 'scripts/ci_docling_assets.py "$RUNNER_TEMP/kotekomi-docling" provision' in browser_job
    assert 'scripts/ci_docling_assets.py "$RUNNER_TEMP/kotekomi-docling" run' in browser_job
    assert 'KOTEKOMI_QPDF_EXECUTABLE="$KOTEKOMI_QPDF_EXECUTABLE"' in browser_job
    assert "UV_NO_SYNC=1 UV_OFFLINE=1" in browser_job
    assert "unshare --net" in browser_job
    assert "./scripts/verify.sh browser" in browser_job

    aggregate_job = _job_block(workflow, "verify")
    assert "name: verify" in aggregate_job, "the aggregate result keeps its stable name"
    assert "if: always()" in aggregate_job
    assert "needs: [fast, shard, browser]" in aggregate_job
    assert "./scripts/verify.sh aggregate \\" in aggregate_job
    assert '"fast=${{ needs.fast.result }}"' in aggregate_job
    assert '"shard=${{ needs.shard.result }}"' in aggregate_job
    assert '"browser=${{ needs.browser.result }}"' in aggregate_job


def test_aggregate_gate_fails_closed() -> None:
    cases = (
        (("fast=success", "shard=success", "browser=success"), 0),
        (("fast=failure", "shard=success", "browser=success"), 1),
        (("fast=success", "shard=cancelled", "browser=success"), 1),
        (("fast=success", "shard=skipped", "browser=success"), 1),
        (("fast=success", "shard=success", "browser=failure"), 1),
        (("fast=success", "shard=success", "browser=cancelled"), 1),
        (("fast=success", "shard=success", "browser=skipped"), 1),
        (("fast=success", "shard=success", "browser="), 1),
        (("fast=success", "shard=", "browser=success"), 1),
        (("fast=success", "shard=success"), 2),
        (("fast=success", "shard=success", "unknown=success"), 2),
        (("fast=success", "shard=success", "shard=success"), 2),
        (("fast=success",), 2),
    )

    for arguments, expected in cases:
        completed = _verify("aggregate", *arguments)
        assert completed.returncode == expected, (
            f"aggregate returned {completed.returncode} for {arguments}: {completed.stderr}"
        )


def test_revision_guard_checks_exact_clean_git_checkpoint(tmp_path: Path) -> None:
    # Exercise actual Git metadata in a disposable repository. Stub uv to
    # prove this preflight never runs tests, installs, or other verification.
    root = tmp_path / "checkpoint"
    scripts = root / "scripts"
    scripts.mkdir(parents=True)
    script = scripts / "verify.sh"
    script.write_bytes(VERIFY_SCRIPT.read_bytes())
    (root / ".gitignore").write_text("private/\n", encoding="utf-8")
    state = root / "state.txt"
    state.write_text("first\n", encoding="utf-8")

    def git(*args: str) -> str:
        result = subprocess.run(
            ["git", *args], cwd=root, capture_output=True, text=True, check=False
        )
        assert result.returncode == 0, result.stderr
        return result.stdout.strip()

    git("init", "--quiet")
    git("add", ".")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "--no-gpg-sign",
        "-m",
        "first",
    )
    first = git("rev-parse", "HEAD")
    first_tree = git("rev-parse", "HEAD^{tree}")

    stub = tmp_path / "stub"
    stub.mkdir()
    _stub_executable(stub, "uv")
    log = tmp_path / "dispatch.log"
    log.write_text("", encoding="utf-8")
    env = {
        **os.environ,
        "PATH": f"{stub}{os.pathsep}{os.environ.get('PATH', '')}",
        "KOTEKOMI_STUB_LOG": str(log),
    }

    def verify_revision(pin: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["bash", str(script), "revision", pin],
            cwd=root,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )

    def exact_revision(pin: str, tree: str) -> None:
        result = verify_revision(pin)
        assert result.returncode == 0, result.stderr
        assert result.stdout == f"revision: commit={pin} tree={tree}\n"

    exact_revision(first, first_tree)
    (root / "private").mkdir()
    (root / "private" / "asset").write_text("ignored private asset", encoding="utf-8")
    exact_revision(first, first_tree)
    state.write_text("second\n", encoding="utf-8")
    dirty = verify_revision(first)
    assert dirty.returncode == 1 and "clean checkout" in dirty.stderr
    git("add", "state.txt")
    git(
        "-c",
        "user.name=Fixture",
        "-c",
        "user.email=fixture@example.invalid",
        "commit",
        "--quiet",
        "--no-gpg-sign",
        "-m",
        "second",
    )
    second = git("rev-parse", "HEAD")
    stale = verify_revision(first)
    assert stale.returncode == 1 and "does not match" in stale.stderr
    exact_revision(second, git("rev-parse", "HEAD^{tree}"))
    (root / "untracked.txt").write_text("untracked", encoding="utf-8")
    assert verify_revision(second).returncode == 1
    assert verify_revision(second[:8]).returncode == 2
    assert not log.read_text(encoding="utf-8")


def test_no_argument_invocation_runs_the_full_gate(tmp_path: Path) -> None:
    calls = _dispatch_calls(tmp_path)

    assert "uv run python scripts/generate_schemas.py" in calls
    assert "git diff --exit-code -- schemas" in calls
    assert "uv run ruff format --check ." in calls
    assert "uv run ruff check" in calls
    assert "uv run pyright" in calls
    assert _pytest_call("--durations=30") in calls
    assert calls.count(BROWSER_CHECK) == 1


def test_explicit_full_mode_runs_the_full_gate(tmp_path: Path) -> None:
    calls = _dispatch_calls(tmp_path, "full")
    assert _pytest_call("--durations=30") in calls
    assert calls.count(BROWSER_CHECK) == 1


def test_pytest_arguments_pass_through_to_the_full_gate(tmp_path: Path) -> None:
    calls = _dispatch_calls(tmp_path, "--junitxml=report.xml")
    assert _pytest_call("--durations=30", "--junitxml=report.xml") in calls
    assert calls.count(BROWSER_CHECK) == 1


def test_fast_mode_and_split_ci_steps_run_the_same_checks_once(tmp_path: Path) -> None:
    plan = _shard_plan()
    smoke_arguments = _string_list(_plan_entry(plan, "smoke"), "pytest_arguments")
    calls = _dispatch_calls(tmp_path, "fast")

    assert _pytest_call(*smoke_arguments) in calls
    assert _pytest_call("--durations=30") not in calls
    assert BROWSER_CHECK not in calls
    assert calls.count("uv run pyright") == 1
    assert _dispatch_calls(tmp_path / "typecheck", "typecheck") == ["uv run pyright"]
    assert _dispatch_calls(tmp_path / "smoke", "fast-smoke") == [
        call for call in calls if call != "uv run pyright"
    ]


def test_browser_mode_runs_the_pinned_browser_driver_once(tmp_path: Path) -> None:
    assert _dispatch_calls(tmp_path, "browser") == [BROWSER_CHECK]


def test_shard_mode_runs_the_planned_selection(tmp_path: Path) -> None:
    for shard in _plan_shards(_shard_plan()):
        name = _string(shard, "name")
        calls = _dispatch_calls(tmp_path / name, "shard", name)
        assert _pytest_call(*_shard_arguments(shard)) in calls
        assert BROWSER_CHECK not in calls
