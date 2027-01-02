import json
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application import read_briefing_citation_registry
from kotekomi_application.evidence_targets import ensure_evidence_target
from kotekomi_domain import (
    Assertion,
    AssertionStatus,
    AssertionType,
    AttributionBasis,
    EpistemicScope,
    EvidenceTarget,
    ProvenanceActivity,
    SourceAuthority,
    TextViewKind,
)
from kotekomi_pipelines.cli import main

FIXTURE_PATH = (
    Path(__file__).resolve().parent
    / "fixtures"
    / "source_files"
    / "anthropic_model_release_review.md"
)
FIXTURE_TITLE = "Anthropic delayed model rollout after U.S. review raised cyber-safety concerns"
SOURCE_URL = "https://example.test/articles/anthropic-review"
PDF_FIXTURE_PATH = (
    Path(__file__).resolve().parents[2]
    / "adapters"
    / "tests"
    / "fixtures"
    / "pdf"
    / "2025-community-health-improvement-plan-press-release.pdf"
)
PDF_SOURCE_URL = "https://example.test/articles/community-health-plan"


def ledger_init_args(ledger_path: Path, archive_path: Path) -> list[str]:
    return [
        "ledger",
        "init",
        "--ledger-path",
        str(ledger_path),
        "--archive-path",
        str(archive_path),
    ]


def processing_config(tmp_path: Path) -> Path:
    config_path = tmp_path / "kotekomi.toml"
    config_path.write_text(
        """
[processing]
representation_policy_version = "deposited-source-v1"
""".lstrip()
    )
    return config_path


def openable_encrypted_pdf(tmp_path: Path) -> Path:
    output = tmp_path / "openable-encrypted.pdf"
    completed = subprocess.run(
        (
            "qpdf",
            "--encrypt",
            "",
            "kotekomi-test-owner-v1",
            "256",
            "--extract=n",
            "--",
            str(PDF_FIXTURE_PATH),
            str(output),
        ),
        check=False,
        capture_output=True,
    )
    assert completed.returncode == 0, completed.stderr.decode("utf-8", errors="replace")
    return output


def test_source_add_file_ingests_fixture_into_ledger_and_archive(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger_path = tmp_path / "ledger" / "kotekomi.db"
    archive_path = tmp_path / "archive"
    config_path = processing_config(tmp_path)
    assert main(ledger_init_args(ledger_path, archive_path)) == 0
    capsys.readouterr()

    exit_code = main(
        [
            "--config",
            str(config_path),
            "source",
            "add-file",
            str(FIXTURE_PATH),
            "--source-url",
            SOURCE_URL,
            "--ledger-path",
            str(ledger_path),
            "--archive-path",
            str(archive_path),
            "--format",
            "json",
        ]
    )

    output = capsys.readouterr().out
    assert exit_code == 0
    result = json.loads(output)
    assert result["status"] == "created"
    assert result["source_id"].startswith("src_")
    with sqlite_ledger_transaction(ledger_path) as repository:
        sources = repository.list_sources()
        documents = repository.list_documents()
        raw_blobs = repository.list_raw_blobs()
        source_captures = repository.list_source_captures()
        document_representations = repository.list_document_representations()
        text_views = repository.list_text_views()
        document_nodes = repository.list_document_nodes()
        parse_quality_reports = repository.list_parse_quality_reports()
        provenance_activities = repository.list_provenance_activities()
    with sqlite3.connect(ledger_path) as connection:
        task_count = connection.execute(
            "SELECT COUNT(*) FROM processing_task_fingerprints"
        ).fetchone()[0]
        attempt_rows = connection.execute(
            "SELECT id FROM processing_attempts ORDER BY started_at, id"
        ).fetchall()
        outcome_rows = connection.execute(
            "SELECT attempt_id, status FROM processing_attempt_outcomes"
        ).fetchall()

    assert len(sources) == 1
    assert len(documents) == 1
    assert len(raw_blobs) == 1
    assert len(source_captures) == 1
    assert len(document_representations) == 1
    assert len(text_views) == 1
    assert len(document_nodes) == 16
    assert len(parse_quality_reports) == 1
    assert len(provenance_activities) == 2
    assert task_count == 1
    assert len(attempt_rows) == 1
    assert outcome_rows == [(attempt_rows[0][0], "succeeded")]
    source = sources[0]
    document = documents[0]
    capture_provenance = next(
        activity
        for activity in provenance_activities
        if activity.activity_type == "deposited_source_capture"
    )
    representation_provenance = next(
        activity
        for activity in provenance_activities
        if activity.activity_type == "source_file_representation"
    )
    assert source.canonical_identity_key == SOURCE_URL
    assert raw_blobs[0].storage_locator.startswith("sources/raw/blb_")
    assert (archive_path / raw_blobs[0].storage_locator).is_file()
    assert capture_provenance.input_ids == (SOURCE_URL, str(FIXTURE_PATH))
    assert capture_provenance.output_ids == (
        source.id,
        raw_blobs[0].id,
        source_captures[0].id,
        document.id,
    )
    assert representation_provenance.input_ids == (
        document.id,
        document_representations[0].processing_task_fingerprint_id,
    )
    assert representation_provenance.output_ids == (
        document_representations[0].id,
        f"tvw_{document_representations[0].id.removeprefix('rep_')}_logical",
        *(node.id for node in sorted(document_nodes, key=lambda n: n.order_index)),
        f"pqr_{document_representations[0].id.removeprefix('rep_')}_quality_v1",
    )
    with sqlite_ledger_transaction(ledger_path) as repository:
        bundle = repository.get_document_representation_bundle(document_representations[0].id)
    assert bundle is not None
    root, *paragraphs = sorted(bundle.nodes, key=lambda n: n.order_index)
    assert (root.start_char, root.end_char) == (0, len(text_views[0].text))
    assert tuple(text_views[0].text[n.start_char : n.end_char] for n in paragraphs) == tuple(
        FIXTURE_PATH.read_text().rstrip("\n").split("\n\n")
    )


@pytest.mark.parametrize("suffix", (".txt", ".md"))
def test_local_text_source_has_exact_ordinary_paragraph_work(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], suffix: str
) -> None:
    from hashlib import sha256

    from kotekomi_application.hybrid_document_orchestration import (
        HybridPolicyManifestInput,
        HybridPolicyPin,
        plan_hybrid_document,
    )

    # Non-ASCII, CRLF, leading indentation, a wrapped line, a blank line
    # with spaces, multiple blank lines and no final newline.
    paragraphs = ("  Cedar chose tea.\r\nA second line.  ", "Mira read café notes.")
    text = "\r\n" + paragraphs[0] + "\r\n \r\n\r\n" + paragraphs[1]
    source = tmp_path / f"notes{suffix}"
    source.write_bytes(text.encode("utf-8"))
    ledger_path = tmp_path / "ledger/kotekomi.db"
    archive_path = tmp_path / "archive"
    assert main(ledger_init_args(ledger_path, archive_path)) == 0
    capsys.readouterr()
    args = [
        "--config",
        str(processing_config(tmp_path)),
        "source",
        "add-file",
        str(source),
        "--source-url",
        "https://example.test/article",
        "--ledger-path",
        str(ledger_path),
        "--archive-path",
        str(archive_path),
        "--format",
        "json",
    ]
    assert main(args) == 0
    captured = json.loads(capsys.readouterr().out)
    archive = LocalArchiveStore(archive_path)
    with sqlite_ledger_transaction(ledger_path) as repo:
        bundle = repo.get_document_representation_bundle(captured["representation_id"])
        assert bundle is not None
        plan = plan_hybrid_document(
            HybridPolicyManifestInput(
                representation_id=bundle.representation.id,
                model_identity={"name": "fixture"},
                generation_parameters={"temperature": 0},
                mention_proposer_identity={"model": "fixture"},
                entity_linker_identity={"model": "fixture"},
                pins=(HybridPolicyPin(kind="prompt", identity="fixture", sha256="a" * 64),),
            ),
            repo,
            archive,
        )
        assert plan.manifest.selected_node_count == 2
        assert plan.manifest.excluded_node_count == 1
        root, *nodes = sorted(bundle.nodes, key=lambda n: n.order_index)
        (view,) = bundle.text_views
        assert view.text == text
        assert tuple(view.text[n.start_char : n.end_char] for n in nodes) == paragraphs
        assert all(n.parent_node_id == root.id and n.node_type == "paragraph" for n in nodes)
        assert tuple(w.paragraph_node_id for w in plan.manifest.work_items) == tuple(
            n.id for n in nodes
        )
        assert tuple(w.source_text_sha256 for w in plan.manifest.work_items) == tuple(
            sha256(p.encode()).hexdigest() for p in paragraphs
        )
    assert main(args) == 0
    replay = json.loads(capsys.readouterr().out)
    assert replay["status"] == "reused"
    with sqlite_ledger_transaction(ledger_path) as repo:
        assert repo.get_document_representation_bundle(captured["representation_id"]) == bundle


def test_local_text_whitespace_is_not_analyzable(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "blank.txt"
    source.write_bytes(b" \r\n\t\n")
    ledger_path = tmp_path / "ledger/kotekomi.db"
    archive_path = tmp_path / "archive"
    assert main(ledger_init_args(ledger_path, archive_path)) == 0
    capsys.readouterr()
    assert (
        main(
            [
                "--config",
                str(processing_config(tmp_path)),
                "source",
                "add-file",
                str(source),
                "--source-url",
                "https://example.test/blank",
                "--ledger-path",
                str(ledger_path),
                "--archive-path",
                str(archive_path),
                "--format",
                "json",
            ]
        )
        == 0
    )
    captured = json.loads(capsys.readouterr().out)
    with sqlite_ledger_transaction(ledger_path) as repo:
        bundle = repo.get_document_representation_bundle(captured["representation_id"])
        assert bundle is not None and len(bundle.nodes) == 1
        assert bundle.quality_report.analyzability.value == "blocked"
        assert bundle.text_views[0].text == source.read_bytes().decode("utf-8")


def test_public_source_add_file_reuses_exact_successful_pdf_task(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_adapters import DoclingPdfParserConfig
    from kotekomi_pipelines import cli

    from packages.adapters.tests.test_pdf_production_path import FixturePdfParser

    parser = FixturePdfParser()

    def fixture_parser(_: DoclingPdfParserConfig) -> FixturePdfParser:
        return parser

    monkeypatch.setattr(cli, "DoclingPdfParser", fixture_parser)
    ledger_path = tmp_path / "ledger" / "kotekomi.db"
    archive_path = tmp_path / "archive"
    config_path = processing_config(tmp_path)
    assert main(ledger_init_args(ledger_path, archive_path)) == 0
    capsys.readouterr()
    args = [
        "--config",
        str(config_path),
        "source",
        "add-file",
        str(PDF_FIXTURE_PATH),
        "--source-url",
        PDF_SOURCE_URL,
        "--ledger-path",
        str(ledger_path),
        "--archive-path",
        str(archive_path),
        "--format",
        "json",
    ]
    assert main(args) == 0
    first = json.loads(capsys.readouterr().out)
    assert first["status"] == "created"
    assert main(args) == 0
    repeated = json.loads(capsys.readouterr().out)
    assert (
        repeated["status"] == "reused"
        and repeated["representation_id"] == first["representation_id"]
    )
    assert parser.parse_calls == 1
    with sqlite_ledger_transaction(ledger_path) as repository:
        (representation,) = repository.list_document_representations()
        attempts = repository.list_processing_attempts(
            representation.processing_task_fingerprint_id
        )
        assert len(attempts) == 2
        original = repository.get_processing_attempt_outcome(attempts[0].id)
        reused = repository.get_processing_attempt_outcome(attempts[1].id)
        assert original is not None and reused is not None
        assert reused.reused_from_attempt_id == original.attempt_id
        assert reused.output_artifacts == original.output_artifacts
        assert len(repository.list_sources()) == len(repository.list_documents()) == 1

    # The build/policy fingerprint changed; the identical raw PDF is not an
    # exact processing task hit and must go through its existing parser.
    config_path.write_text('[processing]\nrepresentation_policy_version = "deposited-source-v2"\n')
    assert main(args) == 0
    changed = json.loads(capsys.readouterr().out)
    assert changed["representation_id"] != first["representation_id"]
    assert parser.parse_calls == 2
    with sqlite_ledger_transaction(ledger_path) as repository:
        assert len(repository.list_document_representations()) == 2
        assert len(repository.list_sources()) == len(repository.list_documents()) == 1


def test_source_add_file_ingests_project_pdf_fixture(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger_path = tmp_path / "ledger" / "kotekomi.db"
    archive_path = tmp_path / "archive"
    config_path = processing_config(tmp_path)
    assert main(ledger_init_args(ledger_path, archive_path)) == 0
    capsys.readouterr()

    exit_code = main(
        [
            "--config",
            str(config_path),
            "source",
            "add-file",
            str(PDF_FIXTURE_PATH),
            "--source-url",
            PDF_SOURCE_URL,
            "--ledger-path",
            str(ledger_path),
            "--archive-path",
            str(archive_path),
            "--format",
            "json",
        ]
    )

    result = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert result["status"] == "created"
    assert result["representation_id"].startswith("rep_")
    assert result["blocking_reasons"] == []
    with sqlite_ledger_transaction(ledger_path) as repository:
        source = repository.list_sources()[0]
        raw_blob = repository.list_raw_blobs()[0]
        representations = repository.list_document_representations()
    assert source.canonical_identity_key == PDF_SOURCE_URL
    assert (archive_path / raw_blob.storage_locator).read_bytes() == PDF_FIXTURE_PATH.read_bytes()
    assert len(representations) == 1

    assert (
        main(
            [
                "retrieval",
                "build-document",
                "--channel",
                "exact-lexical",
                "--representation-id",
                result["representation_id"],
                "--ledger-path",
                str(ledger_path),
                "--format",
                "json",
            ]
        )
        == 0
    )
    build = json.loads(capsys.readouterr().out)
    assert build["status"] == "complete"
    assert build["unit_count"] > 0
    assert (
        main(
            [
                "retrieval",
                "query",
                "--channel",
                "exact-lexical",
                "--representation-id",
                result["representation_id"],
                "--query",
                "community health assessment",
                "--maximum-hits",
                "1",
                "--context-profile",
                "retrieval-validation-v1",
                "--ledger-path",
                str(ledger_path),
                "--format",
                "json",
            ]
        )
        == 0
    )
    query = json.loads(capsys.readouterr().out)
    assert query["status"] == "complete"
    assert query["hits"][0]["selection_reason"] == "exact_before_lexical"
    assert "community health assessment" in query["context_manifest_rendered_input"]

    assert (
        main(
            [
                "--config",
                str(config_path),
                "source",
                "add-file",
                str(PDF_FIXTURE_PATH),
                "--source-url",
                PDF_SOURCE_URL,
                "--ledger-path",
                str(ledger_path),
                "--archive-path",
                str(archive_path),
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out)["status"] == "reused"

    plan_url = "www.healthyjoco.com"
    exact_text = f"The full plan is available at {plan_url}."
    with sqlite_ledger_transaction(ledger_path) as repository:
        bundle = repository.get_document_representation_bundle(representations[0].id)
        assert bundle is not None
        (view,) = (item for item in bundle.text_views if item.kind is TextViewKind.LOGICAL)
        start = view.text.index(exact_text)
        end = start + len(exact_text)
        (node,) = (
            item
            for item in bundle.nodes
            if item.node_type == "paragraph"
            and item.text_view_id == view.id
            and item.start_char <= start < end <= item.end_char
        )
        evidence = EvidenceTarget(
            id="etg_plan_availability",
            source_id=source.id,
            document_id=bundle.representation.document_id,
            representation_id=bundle.representation.id,
            text_view_id=view.id,
            text_view_digest=view.content_digest,
            start_char=start,
            end_char=end,
            exact_text=exact_text,
            normalization_policy=view.normalization_policy,
            node_ids=(node.id,),
            pdf_region_ids=node.source_region_ids,
        )
        ensure_evidence_target(evidence, repository)
        acceptance = ProvenanceActivity(
            id="prv_plan_availability_review",
            activity_type="fixture_review",
            agent="test_operator",
            input_ids=(evidence.id,),
            output_ids=("ast_plan_availability",),
        )
        assertion = Assertion(
            id="ast_plan_availability",
            assertion_type=AssertionType.SOURCE_CLAIM,
            epistemic_scope=EpistemicScope.SOURCE_REPORT,
            subject_value="The full plan",
            predicate="is_available_at",
            object_value=plan_url,
            status=AssertionStatus.REPORTED,
            source_authority=SourceAuthority.UNKNOWN,
            attribution_basis=AttributionBasis.REPORTED_BY_SOURCE,
            source_ids=(source.id,),
            evidence_target_ids=(evidence.id,),
            provenance_activity_ids=(acceptance.id,),
        )
        repository.save_provenance_activity(acceptance)
        repository.save_assertion(assertion)
        accepted = repository.list_accepted_canonical_records()
        provenance = repository.list_provenance_activities()

    briefing_result = subprocess.run(
        [
            str(Path(sys.executable).with_name("kotekomi")),
            "--config",
            str(config_path),
            "briefing",
            "generate",
            "--title",
            "Plan availability",
            "--ledger-path",
            str(ledger_path),
            "--archive-path",
            str(archive_path),
        ],
        capture_output=True,
        text=True,
        check=False,
    )
    assert briefing_result.returncode == 0, briefing_result.stderr
    with sqlite_ledger_transaction(ledger_path) as repository:
        (briefing,) = repository.list_briefings()
        assert briefing.assertion_ids == (assertion.id,)
        assert repository.list_accepted_canonical_records() == accepted
        assert repository.list_model_runs() == ()
        activity = repository.get_provenance_activity(briefing.provenance_activity_id)
        assert activity is not None and activity.activity_type == "briefing_generation"
        assert set(item.id for item in repository.list_provenance_activities()) == {
            activity.id,
            *(item.id for item in provenance),
        }

    archive = LocalArchiveStore(archive_path)
    registry = read_briefing_citation_registry(briefing_id=briefing.id, archive_store=archive)
    (citation,) = (item for item in registry.citations if item.assertion_ids == (assertion.id,))
    claim = f"Source report: {exact_text}"
    assert f"{claim}[{citation.number}]" in archive.read_briefing_markdown(briefing.id)
    assert citation.summary == claim
    assert citation.source_ids == (source.id,)
    assert citation.document_ids == (evidence.document_id,)
    assert citation.evidence_target_ids == (evidence.id,)


def test_source_add_file_ingests_openable_encrypted_pdf(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger_path = tmp_path / "ledger" / "kotekomi.db"
    archive_path = tmp_path / "archive"
    config_path = processing_config(tmp_path)
    encrypted_pdf = openable_encrypted_pdf(tmp_path)
    assert main(ledger_init_args(ledger_path, archive_path)) == 0
    capsys.readouterr()

    exit_code = main(
        [
            "--config",
            str(config_path),
            "source",
            "add-file",
            str(encrypted_pdf),
            "--source-url",
            "https://example.test/articles/openable-encrypted",
            "--ledger-path",
            str(ledger_path),
            "--archive-path",
            str(archive_path),
            "--format",
            "json",
        ]
    )

    result = json.loads(capsys.readouterr().out)
    assert exit_code == 0
    assert result["status"] == "created"
    assert result["representation_id"].startswith("rep_")
    assert list((archive_path / "transformations").glob("blb_*.bin"))


def test_source_add_file_rejects_missing_or_invalid_source_url(
    tmp_path: Path,
) -> None:
    config_path = processing_config(tmp_path)

    with pytest.raises(SystemExit):
        main(["--config", str(config_path), "source", "add-file", str(FIXTURE_PATH)])
    with pytest.raises(ValueError, match="absolute HTTPS URL"):
        main(
            [
                "--config",
                str(config_path),
                "source",
                "add-file",
                str(FIXTURE_PATH),
                "--source-url",
                "http://example.test/article",
            ]
        )


def test_source_add_file_is_idempotent(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    ledger_path = tmp_path / "ledger" / "kotekomi.db"
    archive_path = tmp_path / "archive"
    config_path = processing_config(tmp_path)
    assert main(ledger_init_args(ledger_path, archive_path)) == 0
    capsys.readouterr()
    args = [
        "--config",
        str(config_path),
        "source",
        "add-file",
        str(FIXTURE_PATH),
        "--source-url",
        SOURCE_URL,
        "--ledger-path",
        str(ledger_path),
        "--archive-path",
        str(archive_path),
    ]

    assert main(args) == 0
    capsys.readouterr()
    assert main(args) == 0

    output = capsys.readouterr().out
    assert "Source reused: src_" in output
    with sqlite_ledger_transaction(ledger_path) as repository:
        assert len(repository.list_sources()) == 1
        assert len(repository.list_documents()) == 1
        assert len(repository.list_document_representations()) == 1
        assert len(repository.list_text_views()) == 1
        assert len(repository.list_document_nodes()) == 16
        assert len(repository.list_parse_quality_reports()) == 1
        assert len(repository.list_provenance_activities()) == 2
    with sqlite3.connect(ledger_path) as connection:
        assert (
            connection.execute("SELECT COUNT(*) FROM processing_task_fingerprints").fetchone()[0]
            == 1
        )
        attempts = connection.execute("SELECT id FROM processing_attempts").fetchall()
        outcomes = connection.execute(
            "SELECT attempt_id, status FROM processing_attempt_outcomes"
        ).fetchall()
    assert len(attempts) == 2
    assert {row[0] for row in outcomes} == {row[0] for row in attempts}
    assert {row[1] for row in outcomes} == {"succeeded"}
