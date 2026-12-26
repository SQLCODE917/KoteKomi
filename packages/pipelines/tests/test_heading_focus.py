import hashlib
import json
from pathlib import Path

import kotekomi_pipelines.cli as cli
import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application.context_planning import load_context_manifest
from kotekomi_application.hybrid_mention_interpretation import (
    HybridHeadingExtractionPreview,
    mention_extraction_receipt_from_bytes,
)
from kotekomi_pipelines.cli import main

from packages.application.tests.test_hybrid_mention_preview import (
    FixtureModelRuntime,
    FixtureProposer,
)


def test_explicit_heading_focus_holds_one_exact_authoritative_occurrence(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    ledger_path = tmp_path / "ledger.db"
    config = tmp_path / "kotekomi.toml"
    config.write_text(
        'ledger_path = "ledger.db"\n'
        'archive_path = "archive"\n'
        'runtime_profile = "fixture"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )
    prefix = ["--config", str(config)]
    assert main([*prefix, "ledger", "init"]) == 0
    capsys.readouterr()
    representations: list[str] = []
    fixtures = Path(__file__).resolve().parents[3] / "packages/adapters/tests/fixtures/pdf"
    for path in (
        fixtures / "2025-community-health-improvement-plan-press-release.pdf",
        fixtures / "layout/adversarial_columns_hierarchy_v1.pdf",
    ):
        assert (
            main(
                [
                    *prefix,
                    "source",
                    "add-file",
                    str(path),
                    "--source-url",
                    f"https://example.test/{path.name}",
                    "--format",
                    "json",
                ]
            )
            == 0
        )
        representations.append(json.loads(capsys.readouterr().out)["representation_id"])
    release, control = representations

    with sqlite_ledger_transaction(ledger_path, create=False) as repository:
        bundle = repository.get_document_representation_bundle(release)
        other = repository.get_document_representation_bundle(control)
        assert bundle is not None and other is not None
        document = repository.get_document(bundle.representation.document_id)
        assert document is not None
    first, second = (node for node in bundle.nodes if node.node_type == "heading")
    paragraph = next(node for node in bundle.nodes if node.node_type == "paragraph")
    foreign = next(node for node in other.nodes if node.node_type == "heading")
    view = next(view for view in bundle.text_views if view.id == first.text_view_id)

    def unexpected_runtime(*_args: object, **_kwargs: object) -> None:
        pytest.fail("Explicit heading focus must never construct a model runtime.")

    monkeypatch.setattr(cli, "build_model_task_runtime", unexpected_runtime)
    command = [*prefix, "extraction", "preview-mentions", "--representation-id", release]
    exact = [
        *command,
        "--node-id",
        first.id,
        "--heading-span",
        str(first.start_char),
        str(first.end_char),
    ]
    before = ledger_path.read_bytes()
    for node_id, start, end, message in (
        (foreign.id, foreign.start_char, foreign.end_char, "absent from the requested"),
        (first.id, second.start_char, second.end_char, "complete heading occurrence"),
        (first.id, first.start_char, first.end_char - 1, "complete heading occurrence"),
        (paragraph.id, paragraph.start_char, paragraph.end_char, "requires a heading"),
    ):
        with pytest.raises(ValueError, match=message):
            main([*command, "--node-id", node_id, "--heading-span", str(start), str(end)])
        assert not capsys.readouterr().out
    with pytest.raises(SystemExit) as missing_end:
        main(exact[:-1])
    assert missing_end.value.code == 2
    capsys.readouterr()
    with pytest.raises(ValueError, match="requires --heading-span"):
        main([*command, "--node-id", first.id, "--heading-receipt-id", "ctx_unbound"])
    assert ledger_path.read_bytes() == before

    assert main(exact) == 1
    raw = capsys.readouterr().out
    result = json.loads(raw)
    assert result["status"] == "blocked"
    assert result["reason"] == "heading_mention_execution_requires_receipt"
    assert result["node_type"] == "heading"
    assert result["node_id"] == first.id
    assert result["exact_text"] == view.text[first.start_char : first.end_char]
    assert (result["start_char"], result["end_char"]) == (first.start_char, first.end_char)
    assert result["source_id"] == document.source_id
    assert result["input_blob_digest"] == bundle.representation.input_blob_digest
    assert result["text_view_digest"] == view.content_digest
    assert result["text_view_id"] == view.id
    assert result["source_region_ids"] == list(first.source_region_ids)
    unit_id = result["analysis_unit"]["id"]
    assert result["analysis_unit"]["planner_policy_id"] == "hybrid_heading_mention_focus_v1"
    with sqlite_ledger_transaction(ledger_path, create=False) as repository:
        unit = repository.get_analysis_unit_artifact(unit_id)
        assert unit is not None and unit.payload["focus_node_ids"] == [first.id]
        plan = result["evidence_plan"]
        assert plan["context_status"] == "ready"
        assert plan["context_profile_id"] == "heading-evidence-inspection-v1"
        assert plan["source_segment"] == {
            "label": "s1",
            "start_char": 0,
            "end_char": len(result["exact_text"]),
            "exact_text": result["exact_text"],
        }
        receipt = load_context_manifest(plan["context_manifest_id"], repository)
        assert receipt.manifest_digest == plan["context_manifest_digest"]
        assert receipt.rendered_input_digest == plan["rendered_input_digest"]
        assert receipt.analysis_unit_id == unit_id
        (evidence,) = receipt.evidence_candidates
        assert evidence.node_id == first.id
        assert (
            evidence.text_view_id == view.id
            and evidence.source_region_ids == first.source_region_ids
        )
        assert (evidence.start_char, evidence.end_char) == (first.start_char, first.end_char)
        assert not repository.list_extraction_tasks()
        assert not repository.list_model_runs()
        assert not repository.list_proposed_changes()
        assert not repository.list_assertions()
    assert main(exact) == 1
    assert capsys.readouterr().out == raw

    # The exact receipt is an execution opt-in. Scripted ports only, with the ordinary runner.
    runtime = FixtureModelRuntime(proposal_abstains=True)
    proposer = FixtureProposer(empty=True)

    def scripted_runtime(_config: object) -> FixtureModelRuntime:
        return runtime

    def scripted_proposer(**_kwargs: object) -> FixtureProposer:
        return proposer

    monkeypatch.setattr(cli, "build_model_task_runtime", scripted_runtime)
    monkeypatch.setattr(cli, "GlinerMentionProposer", scripted_proposer)
    execute = ["--heading-receipt-id", receipt.id]
    with pytest.raises(ValueError, match="exact heading evidence receipt"):
        main(
            [
                *command,
                "--node-id",
                second.id,
                "--heading-span",
                str(second.start_char),
                str(second.end_char),
                *execute,
            ]
        )
    assert not runtime.requests and not proposer.inputs

    assert main([*exact, *execute]) == 0
    output = json.loads(capsys.readouterr().out)
    assert output["review_reason"] == "heading_nominal_review_unsupported"
    archive = LocalArchiveStore(tmp_path / "archive")
    preview_bytes = archive.read_hybrid_extraction_preview(output["preview_id"])
    preview = mention_extraction_receipt_from_bytes(preview_bytes)
    assert isinstance(preview, HybridHeadingExtractionPreview)
    assert hashlib.sha256(preview_bytes).hexdigest() == output["sha256"]
    assert preview.heading_source.evidence_manifest_id == receipt.id
    assert preview.heading_source.evidence_manifest_digest == receipt.manifest_digest
    assert preview.heading_source.node_id == first.id
    assert preview.heading_source.source_region_ids == first.source_region_ids
    assert preview.policy_id == "hybrid_heading_mention_preview_v1"
    assert all(
        result["exact_text"][candidate.start : candidate.end] == candidate.text
        for candidate in preview.candidates
    )
    (request,) = (
        request for request in runtime.requests if request.task_type == "hybrid_mention_proposal"
    )
    with sqlite_ledger_transaction(ledger_path, create=False) as repository:
        execution = load_context_manifest(request.context_manifest_id, repository)
        assert execution.id != receipt.id
        assert b"[heading]" in execution.rendered_input
        (proposal_run,) = (
            run
            for run_id in preview.model_run_ids
            if (run := repository.get_model_run(run_id)) is not None
            and run.extraction_task_id == request.extraction_task_id
        )
        assert proposal_run.status.value == "abstained"
        assert archive.read_model_run_output(proposal_run.id) == (
            b"abstain: no source expressions qualify\n"
        )
        assert not repository.list_proposed_changes()
        assert not repository.list_assertions()
    with pytest.raises(ValueError, match="Heading mentions cannot enter paragraph reference"):
        main([*prefix, "extraction", "resolve-references", "--preview-id", preview.id])
