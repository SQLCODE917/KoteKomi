"""Run the pinned browser contract against ordinary disposable ingestion fixtures."""

from __future__ import annotations

import compileall
import json
import os
import select
import shutil
import signal
import subprocess
import sys
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import dataclass
from importlib.util import find_spec
from io import StringIO
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import cast

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_application.graph_patch_review_commands import ReviewPatchRunInput
from kotekomi_application.graph_patch_review_commit import ReviewPatchDecisionReceipt
from kotekomi_pipelines.config import load_config
from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

from packages.pipelines.tests.test_operator_journey import seed_held_event_fixture
from packages.pipelines.tests.test_order_title_review import seed_signing_fixture
from packages.pipelines.tests.test_p14_implicit_standing_evidence import (
    seed_literal_subject_review_fixture,
    seed_organization_class_association_fixture,
    seed_reporting_origin_review_fixture,
)
from packages.pipelines.tests.test_quoted_subject_review import seed_authored_quote_fixture

BROWSER_DIR = Path(__file__).resolve().parent
REPO_ROOT = BROWSER_DIR.parents[3]
NODE_VERSION = "v24.22.0"


@dataclass(frozen=True)
class BrowserFixture:
    config: Path
    ledger: Path
    archive: Path
    run_id: str
    patches: tuple[str, ...]


def _fixture(root: Path, *, quote: bool) -> BrowserFixture:
    output, errors = StringIO(), StringIO()
    try:
        with (
            pytest.MonkeyPatch.context() as monkeypatch,
            redirect_stdout(output),
            redirect_stderr(errors),
        ):
            if quote:
                config = seed_authored_quote_fixture(root, monkeypatch).config
            else:
                config, _ = seed_organization_class_association_fixture(root, monkeypatch)
        assert not errors.getvalue(), errors.getvalue()
    except Exception:
        print(output.getvalue(), errors.getvalue(), file=sys.stderr)
        raise
    ledger_path = root / "state/kotekomi.db"
    archive = root / "state/archive"
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (run,) = ledger.list_ingestion_runs()
        assert not ledger.list_assertions() and not ledger.list_review_patch_decision_receipts()
    service = create_review_patch_command_service(
        load_config(
            config_path=config, ledger_path_override=ledger_path, archive_path_override=archive
        )
    )
    queue = service.list(ReviewPatchRunInput(ingestion_run_id=run.id))
    patches = tuple(item.patch_id for item in queue.items if item.preflight_proof_ids)
    assert len(patches) == (1 if quote else 2)
    return BrowserFixture(config, ledger_path, archive, run.id, patches)


def _held_fixture(root: Path, *, title: bool = False) -> BrowserFixture:
    journey = seed_signing_fixture(root) if title else seed_held_event_fixture(root)
    service = create_review_patch_command_service(
        load_config(
            config_path=journey.config,
            ledger_path_override=journey.ledger,
            archive_path_override=journey.archive,
        )
    )
    board = service.board(ReviewPatchRunInput(ingestion_run_id=journey.run_id))
    (member,) = tuple(
        m
        for m in board.members
        if m.record_type == "Event"
        and isinstance(lineage := m.proposed_body.get("hybrid_lineage"), dict)
        and lineage.get("source_grounded_event_id") == journey.event_id
    )
    assert member.disposition == "held"
    return BrowserFixture(
        journey.config, journey.ledger, journey.archive, journey.run_id, (member.proposal_id,)
    )


def _literal_fixture(root: Path, *, attributed: bool = False) -> BrowserFixture:
    root.mkdir()
    with pytest.MonkeyPatch.context() as monkeypatch:
        seed = (
            seed_reporting_origin_review_fixture
            if attributed
            else seed_literal_subject_review_fixture
        )
        config, run_id, patch_id = seed(root, monkeypatch)
    return BrowserFixture(
        config, root / "state/kotekomi.db", root / "state/archive", run_id, (patch_id,)
    )


def _child_environment() -> dict[str, str]:
    environment = dict(os.environ)
    environment.pop("NODE_PATH", None)
    packages = REPO_ROOT / "packages"
    source_paths = [
        REPO_ROOT,
        *(p / "src" for p in sorted(packages.iterdir()) if (p / "src").is_dir()),
    ]
    environment["PYTHONPATH"] = os.pathsep.join(str(path) for path in source_paths)
    return environment


def _browser_result(
    fixture: BrowserFixture, scenario: str, node: str, *, raw_result_path: Path | None = None
) -> tuple[ReviewPatchDecisionReceipt, ...]:
    environment = _child_environment()
    args = [
        sys.executable,
        "-B",
        "-c",
        "from kotekomi_pipelines.cli import entrypoint; entrypoint()",
        "--config",
        str(fixture.config),
        "review",
        "ui",
        "--ingestion-run",
        fixture.run_id,
        "--reviewer",
        "browser-contract-fixture",
        "--ledger-path",
        str(fixture.ledger),
        "--archive-path",
        str(fixture.archive),
    ]
    process = subprocess.Popen(
        args,
        cwd=REPO_ROOT,
        env=environment,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    try:
        assert process.stdout is not None
        assert select.select([process.stdout], [], [], 15)[0], "Review CLI never announced listener"
        line = process.stdout.readline().strip()
        assert line.startswith("Review UI: http://127.0.0.1:"), line
        url = line.removeprefix("Review UI: ")
        first, last = fixture.patches[0], fixture.patches[-1]
        completed = subprocess.run(
            [node, str(BROWSER_DIR / "review-workspace.cjs"), url, first, last, "", scenario],
            cwd=BROWSER_DIR,
            env=environment,
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
        if raw_result_path is not None:
            raw_result_path.write_text(completed.stdout, encoding="utf-8")
            raw_result_path.with_suffix(".stderr").write_text(completed.stderr, encoding="utf-8")
        assert completed.returncode == 0, completed.stderr
        raw = cast(dict[str, object], json.loads(completed.stdout))
        values = raw["receipts"]
        assert isinstance(values, list)
        receipts = tuple(
            ReviewPatchDecisionReceipt.model_validate_json(json.dumps(item))
            for item in cast(list[object], values)
        )
        print(f"{scenario}: {len(receipts)} exact browser receipt(s); runtime {raw['runtime']}")
        return receipts
    finally:
        # Stop the listener and join its owned workers before releasing fixture
        # resources. Timeout escalation reports a failed test, not success.
        if process.poll() is None:
            process.send_signal(signal.SIGINT)
        try:
            stdout, stderr = process.communicate(timeout=20)
        except subprocess.TimeoutExpired:
            process.kill()
            process.communicate()
            raise
        assert process.returncode == 0 and not stdout.strip() and not stderr.strip(), (
            process.returncode,
            stdout,
            stderr,
        )


def _assert_durable(
    fixture: BrowserFixture, receipts: tuple[ReviewPatchDecisionReceipt, ...], *, quote: bool
) -> None:
    with sqlite_ledger_transaction(fixture.ledger, create=False) as ledger:
        durable = ledger.list_review_patch_decision_receipts()
        assert {r.receipt_sha256 for r in durable} == {r.receipt_sha256 for r in receipts}
        assert len(durable) == len(receipts)
        (assertion,) = ledger.list_assertions()
        if quote:
            (receipt,) = receipts
            assert receipt.commit_input.decision == "approve"
            assert receipt.review_request.edit is not None
            assert receipt.review_request.edit.canonical_predicate == "reported"
            assert receipt.review_request.edit.subject_connection is None
            (actor,) = ledger.list_actors()
            (event,) = ledger.list_events()
            assert event.participant_actor_ids == (actor.id,)
            assert assertion.predicate == "reported"
            assert assertion.relation_text == "wrote"
            assert assertion.qualified_event_id == event.id
            assert any(result.disposition == "edited" for result in receipt.results)
        else:
            approved, rejected = receipts
            assert approved.commit_input.decision == "approve"
            assert approved.review_request.edit is None
            assert rejected.commit_input.decision == "reject"
            assert rejected.commit_input.patch_id != approved.commit_input.patch_id
            assert len(rejected.results) == 1 and rejected.results[0].disposition == "rejected"


def _assert_held_durable(
    fixture: BrowserFixture,
    receipts: tuple[ReviewPatchDecisionReceipt, ...],
    *,
    title: bool = False,
) -> None:
    (receipt,) = receipts
    assert receipt.review_request.held_choice is not None
    decision = receipt.review_request.held_choice.decision
    assert decision.predicate == ("sign" if title else "shared_plan")
    with sqlite_ledger_transaction(fixture.ledger, create=False) as ledger:
        assert ledger.list_review_patch_decision_receipts() == (receipt,)
        (assertion,) = ledger.list_assertions()
        (event,) = ledger.list_events()
        if title:
            (actor,) = ledger.list_actors()
            (review,) = ledger.list_event_construction_reviews()
            assert event.participant_actor_ids == (actor.id,)
            assert assertion.subject_entity_id == actor.id
            assert decision.object_title_choice_id is not None
            assert review.reviewed_object_title_id == decision.object_title_choice_id
            assert assertion.object_value == 'a resolution "Improving Bus Access"'
        else:
            (organization,) = ledger.list_organizations()
            assert event.participant_organization_ids == (organization.id,)
            assert assertion.subject_entity_id == organization.id
        assert assertion.predicate == decision.predicate
        assert len(ledger.list_identity_occurrences()) == 1
        pending = receipt.review_request.held_choice.pending_subject_proposal_id
        expected = ["approved", "approved", "edited"]
        if pending is not None:
            assert receipt.results[0].proposal_id == pending
            assert receipt.results[0].record_id == assertion.subject_entity_id
            expected.insert(0, "approved")
        assert [r.disposition for r in receipt.results] == expected


def _assert_literal_durable(
    fixture: BrowserFixture,
    receipts: tuple[ReviewPatchDecisionReceipt, ...],
    *,
    approve: bool,
    attributed: bool = False,
) -> None:
    (receipt,) = receipts
    choice = receipt.review_request.held_choice
    assert choice is not None
    assert choice.decision.identity_decision == "literal_source"
    assert choice.decision.identity_kind is None and choice.pending_subject_proposal_id is None
    with sqlite_ledger_transaction(fixture.ledger, create=False) as ledger:
        assert ledger.list_review_patch_decision_receipts() == (receipt,)
        assert not ledger.list_actors()
        assert len(ledger.list_organizations()) == int(approve and attributed)
        assert not ledger.list_identity_occurrences() and not ledger.list_events()
        assert len(receipt.results) == 1 + int(approve and attributed)
        assert len(ledger.list_assertions()) == int(approve)
        if approve:
            (assertion,) = ledger.list_assertions()
            assert receipt.results[-1].record_id == assertion.id
            assert assertion.subject_entity_id is None and assertion.object_entity_id is None
            if attributed:
                (publisher,) = ledger.list_organizations()
                selected = choice.decision.reporting_origin_identity
                assert selected is not None and selected.record_id == publisher.id
                assert receipt.results[0].record_id == publisher.id
                assert assertion.attributed_to_id == publisher.id
                assert assertion.epistemic_scope.value == "attributed_statement"
                assert assertion.source_authority.value == "secondary"
                assert assertion.attribution_basis.value == "reported_by_source"
                assert (
                    assertion.subject_value == "officials" and assertion.object_value == "a policy"
                )
                assert assertion.relation_text == "adopted"
                assert assertion.qualifiers["reporting_carrier"] == "According to Gazette"
            else:
                assert choice.decision.reporting_origin_identity is None
                assert assertion.subject_value == "The agreement between Mira and Harbor"
                assert assertion.relation_text == "caused" and assertion.object_value == "delays"
            assert (
                assertion.subject_source
                and assertion.source_relation
                and assertion.literal_object_source
            )
            assert assertion.predicate == ("adopted" if attributed else "caused")
        else:
            assert receipt.results[0].disposition == "rejected"


def main() -> None:
    node = shutil.which("node")
    assert node is not None, "Install the pinned Node runtime before browser verification."
    version = subprocess.run([node, "--version"], capture_output=True, text=True, check=True)
    assert version.stdout.strip() == NODE_VERSION, f"Browser gate requires Node {NODE_VERSION}"
    os.environ["PYTHONPATH"] = _child_environment()["PYTHONPATH"]
    os.environ.pop("NODE_PATH", None)
    # Compile the locked sentence-boundary dependency during test setup.
    # A cold install emits its upstream SyntaxWarnings; leave those visible here,
    # rather than relaxing the child server's strict runtime stderr assertion.
    pysbd = find_spec("pysbd")
    assert pysbd is not None and pysbd.submodule_search_locations is not None
    (dependency,) = pysbd.submodule_search_locations
    assert compileall.compile_dir(dependency, quiet=1)
    with TemporaryDirectory(prefix="kotekomi-browser-") as directory:
        for quote, scenario in ((False, "responsive-ci"), (True, "quote-ci")):
            fixture = _fixture(Path(directory) / scenario, quote=quote)
            receipts = _browser_result(fixture, scenario, node)
            _assert_durable(fixture, receipts, quote=quote)
        held_fixture = _held_fixture(Path(directory) / "held-ci")
        _assert_held_durable(held_fixture, _browser_result(held_fixture, "held-ci", node))
        title_fixture = _held_fixture(Path(directory) / "held-title-ci", title=True)
        _assert_held_durable(
            title_fixture, _browser_result(title_fixture, "held-title-ci", node), title=True
        )
        for approve in (True, False):
            scenario = "literal-approve-ci" if approve else "literal-reject-ci"
            literal_fixture = _literal_fixture(Path(directory) / scenario)
            _assert_literal_durable(
                literal_fixture, _browser_result(literal_fixture, scenario, node), approve=approve
            )
        attributed_fixture = _literal_fixture(
            Path(directory) / "attributed-literal-ci", attributed=True
        )
        _assert_literal_durable(
            attributed_fixture,
            _browser_result(attributed_fixture, "attributed-literal-ci", node),
            approve=True,
            attributed=True,
        )


if __name__ == "__main__":
    main()
