import hashlib
import sqlite3
from datetime import UTC, datetime, timedelta
from enum import Enum
from pathlib import Path
from types import UnionType
from typing import Annotated, Literal, Union, get_args, get_origin

import pytest
from kotekomi_adapters import (
    ImmutableRecordConflict,
    NonDeterministicParserOutputConflict,
    SQLiteLedgerInitializer,
    SQLiteLedgerRepository,
    sqlite_ledger_transaction,
)
from kotekomi_application import (
    BuildIdentity,
    BundleCommitDisposition,
    deterministic_representation_id,
    processing_attempt_outcome,
    processing_task_fingerprint,
)
from kotekomi_domain import (
    DocumentEdge,
    DocumentEdgeProvenanceKind,
    DocumentNode,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    OutputDisposition,
    ParseQualityReport,
    ProcessingArtifactKind,
    ProcessingArtifactRef,
    ProcessingAttempt,
    ProcessingAttemptOutcome,
    ProcessingAttemptStatus,
    ProvenanceActivity,
    RawBlob,
    RepresentationAnalyzability,
    SourceCoordinateSystem,
    SourceRegion,
    TextView,
    TextViewKind,
    canonical_representation_digest,
)
from kotekomi_domain.models import JsonValue
from pydantic import BaseModel

from .domain_fixtures import sample_domain_records

NOW = datetime(2026, 7, 11, tzinfo=UTC)
INPUT_DIGEST = "a" * 64
CONFIG_DIGEST = "b" * 64
LARGE_PARAGRAPH_COUNT = 4096
UNRELATED_REPRESENTATION_COUNT = 6
UNRELATED_PARAGRAPH_COUNT = 256
REPRESENTATION_CHILD_INDEXES = {
    "text_views": "idx_text_views_representation_id",
    "document_nodes": "idx_document_nodes_representation_id",
    "document_edges": "idx_document_edges_representation_id",
    "source_regions": "idx_source_regions_representation_id",
    "parse_quality_reports": "idx_parse_quality_reports_representation_id",
}


def initialize_ledger_with_representation_parent(ledger_path: Path) -> None:
    SQLiteLedgerInitializer(ledger_path).initialize()
    source, document = sample_domain_records()[5:7]
    with sqlite_ledger_transaction(ledger_path) as repository:
        repository.save_source(source)
        repository.save_document(document.model_copy(update={"id": "doc_representation_fixture"}))
        repository.save_raw_blob(
            RawBlob(
                id="blb_representation_fixture",
                hash_algorithm="sha256",
                digest=INPUT_DIGEST,
                byte_length=1,
                media_type="application/octet-stream",
                storage_locator="sources/raw/blb_representation_fixture.bin",
            )
        )


def ensure_bundle_task(
    repository: SQLiteLedgerRepository, candidate: DocumentRepresentationBundle
) -> None:
    """Install the processing-task owner required by a fixture bundle."""
    representation = candidate.representation
    task = processing_task_fingerprint(
        task_kind=f"fixture_representation_{representation.processing_task_fingerprint_id}",
        document_id=representation.document_id,
        blob_id="blb_representation_fixture",
        input_digest=representation.input_blob_digest,
        processor_name=representation.parser_name,
        processor_version=representation.parser_version,
        processor_config_digest=representation.parser_config_digest,
        build_identity=BuildIdentity("fixture", "fixture", "c" * 64, "1"),
        policy_id="fixture_policy",
        output_contract_version="1",
    ).model_copy(update={"id": representation.processing_task_fingerprint_id})
    repository.ensure_processing_task_fingerprint(task)


def _successful_representation_outcome(
    *, attempt: ProcessingAttempt, representation_id: str
) -> ProcessingAttemptOutcome:
    return processing_attempt_outcome(
        attempt=attempt,
        status=ProcessingAttemptStatus.SUCCEEDED,
        finished_at=NOW,
        output_disposition=OutputDisposition.CREATED,
        output_artifacts=(
            ProcessingArtifactRef(
                kind=ProcessingArtifactKind.DOCUMENT_REPRESENTATION,
                artifact_id=representation_id,
                role="canonical_document_representation",
            ),
        ),
    )


def bundle(
    *,
    parser_version: str = "1",
    parser_config_digest: str = CONFIG_DIGEST,
    task_fingerprint_id: str | None = None,
    created_at: datetime = NOW,
    text: str = "hello",
    metric_values: dict[str, JsonValue] | None = None,
) -> DocumentRepresentationBundle:
    resolved_task_id = task_fingerprint_id or (
        f"ptf_{hashlib.sha256(f'{parser_version}:{parser_config_digest}'.encode()).hexdigest()[:24]}"
    )
    representation_id = deterministic_representation_id(resolved_task_id)
    representation_key = representation_id.removeprefix("rep_")
    text_view = TextView(
        id=f"tvw_{representation_key}_logical",
        representation_id=representation_id,
        kind=TextViewKind.LOGICAL,
        content_digest=hashlib.sha256(text.encode()).hexdigest(),
        text=text,
        normalization_policy="fixture_v1",
    )
    root = DocumentNode(
        id=f"nod_{representation_key}_document",
        representation_id=representation_id,
        node_type="document",
        order_index=0,
        text_view_id=text_view.id,
        start_char=0,
        end_char=len(text),
    )
    quality_report = ParseQualityReport(
        id=f"pqr_{representation_key}_quality_v1",
        representation_id=representation_id,
        metric_values=metric_values
        if metric_values is not None
        else {"text_char_count": len(text)},
        analyzability=RepresentationAnalyzability.ACCEPTABLE,
    )
    template = DocumentRepresentation(
        id=representation_id,
        document_id="doc_representation_fixture",
        parser_name="fixture_parser",
        parser_version=parser_version,
        parser_config_digest=parser_config_digest,
        processing_task_fingerprint_id=resolved_task_id,
        input_blob_digest=INPUT_DIGEST,
        canonical_output_digest="0" * 64,
        created_at=created_at,
    )
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=(text_view,),
                nodes=(root,),
                edges=(),
                source_regions=(),
                quality_report=quality_report,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=(text_view,),
        nodes=(root,),
        quality_report=quality_report,
    )


def synthetic_bundle(
    *, task_fingerprint_id: str, paragraph_count: int
) -> DocumentRepresentationBundle:
    representation_id = deterministic_representation_id(task_fingerprint_id)
    representation_key = representation_id.removeprefix("rep_")
    text = "x" * paragraph_count
    text_view = TextView(
        id=f"tvw_{representation_key}_logical",
        representation_id=representation_id,
        kind=TextViewKind.LOGICAL,
        content_digest=hashlib.sha256(text.encode()).hexdigest(),
        text=text,
        normalization_policy="synthetic_v1",
    )
    source_region = SourceRegion(
        id=f"srg_{representation_key}_page_1",
        representation_id=representation_id,
        coordinate_system=SourceCoordinateSystem.PDF_POINTS_TOP_LEFT_V1,
        page_number=1,
        page_width=612,
        page_height=792,
        left=0,
        top=0,
        right=612,
        bottom=792,
        rotation_applied=0,
    )
    root = DocumentNode(
        id=f"nod_{representation_key}_document",
        representation_id=representation_id,
        node_type="document",
        order_index=0,
        text_view_id=text_view.id,
        start_char=0,
        end_char=len(text),
    )
    paragraphs = tuple(
        DocumentNode(
            id=f"nod_{representation_key}_paragraph_{index}",
            representation_id=representation_id,
            parent_node_id=root.id,
            node_type="paragraph",
            order_index=index,
            text_view_id=text_view.id,
            start_char=index,
            end_char=index + 1,
            source_region_ids=(source_region.id,),
            source_page_numbers=(1,),
            source_text_digest=hashlib.sha256(text[index : index + 1].encode()).hexdigest(),
        )
        for index in range(paragraph_count)
    )
    edge = DocumentEdge(
        id=f"deg_{representation_key}_root_to_first_paragraph",
        representation_id=representation_id,
        from_node_id=root.id,
        to_node_id=paragraphs[0].id,
        edge_type="contains",
        provenance_kind=DocumentEdgeProvenanceKind.DETERMINISTIC,
        provenance_id="synthetic_v1",
    )
    quality_report = ParseQualityReport(
        id=f"pqr_{representation_key}_quality_v1",
        representation_id=representation_id,
        metric_values={"text_char_count": len(text)},
        analyzability=RepresentationAnalyzability.ACCEPTABLE,
    )
    template = DocumentRepresentation(
        id=representation_id,
        document_id="doc_representation_fixture",
        parser_name="synthetic_parser",
        parser_version="1",
        parser_config_digest=CONFIG_DIGEST,
        processing_task_fingerprint_id=task_fingerprint_id,
        input_blob_digest=INPUT_DIGEST,
        canonical_output_digest="0" * 64,
        created_at=NOW,
    )
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=(text_view,),
                nodes=(root, *paragraphs),
                edges=(edge,),
                source_regions=(source_region,),
                quality_report=quality_report,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=(text_view,),
        nodes=(root, *paragraphs),
        edges=(edge,),
        source_regions=(source_region,),
        quality_report=quality_report,
    )


def test_representation_bundle_reuses_a_semantic_replay_after_restart(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    original = bundle()
    replay = bundle(created_at=NOW + timedelta(minutes=1))

    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, original)
        created = repository.commit_document_representation_bundle(original)
    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, replay)
        reused = repository.commit_document_representation_bundle(replay)
        stored = repository.get_document_representation_bundle(original.representation.id)

    assert created.disposition is BundleCommitDisposition.CREATED
    assert reused.disposition is BundleCommitDisposition.REUSED
    assert original.representation.id == replay.representation.id
    assert stored is not None
    assert stored.representation.created_at == NOW


def test_representation_reuse_shares_only_frozen_source_record_types() -> None:
    def assert_immutable(annotation: object) -> None:
        origin = get_origin(annotation)
        args: tuple[object, ...] = get_args(annotation)
        if origin is Annotated:
            assert_immutable(args[0])
        elif origin in (tuple, frozenset, Union, UnionType):
            for item in args:
                if item is not Ellipsis:
                    assert_immutable(item)
        elif origin is Literal:
            for item in args:
                assert_immutable(type(item))
        elif isinstance(annotation, type) and issubclass(annotation, BaseModel):
            assert annotation.model_config.get("frozen")
            for field in annotation.model_fields.values():
                assert_immutable(field.annotation)
        else:
            assert (
                annotation in (str, int, float, bool, datetime, type(None))
                or isinstance(annotation, type)
                and issubclass(annotation, Enum)
            ), f"Unisolated mutable or unknown source field: {annotation!r}"

    assert DocumentRepresentationBundle.model_config.get("frozen")
    for name, field in DocumentRepresentationBundle.model_fields.items():
        if name != "quality_report":
            assert_immutable(field.annotation)
    assert (
        DocumentRepresentationBundle.model_fields["quality_report"].annotation is ParseQualityReport
    )


def test_verified_representation_reuse_is_owned_by_one_sqlite_snapshot(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    original = bundle(metric_values={"text_char_count": 5, "nested": {"values": ["original"]}})
    later = bundle(parser_version="2")
    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, original)
        repository.commit_document_representation_bundle(original)

    with sqlite3.connect(ledger_path) as connection:
        repository = SQLiteLedgerRepository(connection)
        with pytest.raises(RuntimeError, match="transaction"):
            with repository.reuse_verified_document_representation_bundles():
                pass
        connection.execute("BEGIN")
        reads: list[str] = []
        read_quality = repository.list_parse_quality_reports_for_representation

        def count_materialization(record_id: str):
            reads.append(record_id)
            return read_quality(record_id)

        monkeypatch.setattr(
            repository, "list_parse_quality_reports_for_representation", count_materialization
        )
        with repository.reuse_verified_document_representation_bundles():
            first = repository.get_document_representation_bundle(original.representation.id)
            assert first == original and first is not None
            first.quality_report.metric_values["text_char_count"] = 999
            nested = first.quality_report.metric_values["nested"]
            assert isinstance(nested, dict) and isinstance(nested["values"], list)
            nested["values"].append("mutated")
            second = repository.get_document_representation_bundle(original.representation.id)
            assert second == original and second is not None
            second.quality_report.metric_values["text_char_count"] = 998
            nested = second.quality_report.metric_values["nested"]
            assert isinstance(nested, dict) and isinstance(nested["values"], list)
            nested["values"].append("mutated again")
            assert (
                repository.get_document_representation_bundle(original.representation.id)
                == original
            )
            assert reads == [original.representation.id]

            assert repository.get_document_representation_bundle(later.representation.id) is None
            connection.execute("SAVEPOINT temporary_later")
            ensure_bundle_task(repository, later)
            repository.commit_document_representation_bundle(later)
            assert repository.get_document_representation_bundle(later.representation.id) == later
            assert (
                repository.get_document_representation_bundle(original.representation.id)
                == original
            )
            assert reads.count(original.representation.id) == 2
            connection.execute("ROLLBACK TO SAVEPOINT temporary_later")
            connection.execute("RELEASE SAVEPOINT temporary_later")
            assert repository.get_document_representation_bundle(later.representation.id) is None

        with repository.reuse_verified_document_representation_bundles():
            assert (
                repository.get_document_representation_bundle(original.representation.id)
                == original
            )
            # Deliberate corruption in a disposable transaction: temporarily
            # remove the immutable-row guard so the content check is reached.
            connection.execute("DROP TRIGGER immutable_text_views_no_update")
            view = original.text_views[0]
            connection.execute(
                "UPDATE text_views SET payload_json = ? WHERE id = ?",
                (view.model_copy(update={"text": "tampered"}).model_dump_json(), view.id),
            )
            with pytest.raises(ValueError, match="content_digest"):
                repository.get_document_representation_bundle(original.representation.id)
        connection.rollback()
    with sqlite_ledger_transaction(ledger_path) as repository:
        with repository.reuse_verified_document_representation_bundles():
            assert (
                repository.get_document_representation_bundle(original.representation.id)
                == original
            )
            assert repository.get_document_representation_bundle(later.representation.id) is None

    # Concurrent commits cannot reinterpret an existing read snapshot.
    # A fresh transaction must not reuse that snapshot, even on the same
    # connection after a deliberately adversarial transaction restart.
    with sqlite3.connect(ledger_path) as setup:
        assert setup.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    with sqlite3.connect(ledger_path) as reader:
        reader.execute("BEGIN")
        repository = SQLiteLedgerRepository(reader)
        with repository.reuse_verified_document_representation_bundles():
            assert (
                repository.get_document_representation_bundle(original.representation.id)
                == original
            )
            with sqlite3.connect(ledger_path) as writer:
                writer.execute("DROP TRIGGER immutable_text_views_no_update")
                view = original.text_views[0]
                writer.execute(
                    "UPDATE text_views SET payload_json = ? WHERE id = ?",
                    (view.model_copy(update={"text": "other snapshot"}).model_dump_json(), view.id),
                )
            assert (
                repository.get_document_representation_bundle(original.representation.id)
                == original
            )
            reader.rollback()
            reader.execute("BEGIN")
            with pytest.raises(ValueError, match="content_digest"):
                repository.get_document_representation_bundle(original.representation.id)


def test_representation_bundle_load_uses_representation_ownership_indexes(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    first = bundle(parser_version="1")
    second = bundle(parser_version="2")

    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, first)
        ensure_bundle_task(repository, second)
        repository.commit_document_representation_bundle(first)
        repository.commit_document_representation_bundle(second)
        assert repository.get_document_representation_bundle(first.representation.id) == first

    with sqlite3.connect(ledger_path) as connection:
        query_plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT payload_json FROM text_views WHERE representation_id = ?",
            (first.representation.id,),
        ).fetchall()
    assert any("idx_text_views_representation_id" in row[-1] for row in query_plan)


def test_large_representation_bundle_load_uses_only_owned_rows(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    target = synthetic_bundle(
        task_fingerprint_id="ptf_large_target",
        paragraph_count=LARGE_PARAGRAPH_COUNT,
    )
    unrelated_bundles = tuple(
        synthetic_bundle(
            task_fingerprint_id=f"ptf_unrelated_{index}",
            paragraph_count=UNRELATED_PARAGRAPH_COUNT,
        )
        for index in range(UNRELATED_REPRESENTATION_COUNT)
    )

    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, target)
        repository.commit_document_representation_bundle(target)
        for unrelated_bundle in unrelated_bundles:
            ensure_bundle_task(repository, unrelated_bundle)
            repository.commit_document_representation_bundle(unrelated_bundle)

    with sqlite_ledger_transaction(ledger_path) as repository:
        loaded = repository.get_document_representation_bundle(target.representation.id)

    assert loaded is not None
    assert loaded.representation == target.representation
    assert loaded.text_views == target.text_views
    assert loaded.nodes == tuple(sorted(target.nodes, key=lambda node: node.id))
    assert loaded.edges == target.edges
    assert loaded.source_regions == target.source_regions
    assert loaded.quality_report == target.quality_report
    with sqlite3.connect(ledger_path) as connection:
        for table_name, index_name in REPRESENTATION_CHILD_INDEXES.items():
            query_plan = connection.execute(
                f"EXPLAIN QUERY PLAN SELECT payload_json FROM {table_name} "
                "WHERE representation_id = ? ORDER BY id",
                (target.representation.id,),
            ).fetchall()
            assert any(index_name in row[-1] for row in query_plan)


def test_representation_bundle_rejects_nondeterministic_output_without_mutation(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    original = bundle()
    different_output = bundle(text="different")

    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, original)
        repository.commit_document_representation_bundle(original)
    with pytest.raises(NonDeterministicParserOutputConflict):
        with sqlite_ledger_transaction(ledger_path) as repository:
            ensure_bundle_task(repository, different_output)
            repository.commit_document_representation_bundle(different_output)
    with sqlite_ledger_transaction(ledger_path) as repository:
        stored = repository.get_document_representation_bundle(original.representation.id)

    assert stored == original


def test_representation_bundle_rejects_partial_child_conflict_without_siblings(
    tmp_path: Path,
) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    candidate = bundle()
    conflicting_view = candidate.text_views[0].model_copy(
        update={"representation_id": "rep_other", "text": "other"}
    )
    conflicting_view = conflicting_view.model_copy(
        update={"content_digest": hashlib.sha256(b"other").hexdigest()}
    )

    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, candidate)
        repository.save_document_representation(
            candidate.representation.model_copy(update={"id": "rep_other"})
        )
        repository.save_text_view(conflicting_view)
    with pytest.raises(ImmutableRecordConflict) as exc_info:
        with sqlite_ledger_transaction(ledger_path) as repository:
            repository.commit_document_representation_bundle(candidate)
    with sqlite_ledger_transaction(ledger_path) as repository:
        assert repository.get_document_representation(candidate.representation.id) is None
        assert repository.get_document_node(candidate.nodes[0].id) is None
        assert repository.get_parse_quality_report(candidate.quality_report.id) is None
    assert exc_info.value.record_type == "TextView"


def test_representation_bundle_rejects_a_partial_preexisting_representation(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    candidate = bundle()

    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, candidate)
        repository.save_document_representation(candidate.representation)
    with pytest.raises(ImmutableRecordConflict, match="DocumentRepresentationBundle"):
        with sqlite_ledger_transaction(ledger_path) as repository:
            repository.commit_document_representation_bundle(candidate)
    with sqlite_ledger_transaction(ledger_path) as repository:
        assert (
            repository.get_document_representation(candidate.representation.id)
            == candidate.representation
        )
        assert repository.get_text_view(candidate.text_views[0].id) is None


@pytest.mark.parametrize("mismatch", ("outcome_artifact", "attempt_task", "outcome_attempt"))
def test_processing_bundle_commit_rejects_output_not_bound_to_its_task(
    tmp_path: Path,
    mismatch: str,
) -> None:
    ledger_path = tmp_path / "ledger.db"
    initialize_ledger_with_representation_parent(ledger_path)
    candidate = bundle()

    with sqlite_ledger_transaction(ledger_path) as repository:
        ensure_bundle_task(repository, candidate)
        attempt_task_id = candidate.representation.processing_task_fingerprint_id
        if mismatch == "attempt_task":
            wrong_task = processing_task_fingerprint(
                task_kind="wrong_fixture_representation",
                document_id=candidate.representation.document_id,
                blob_id="blb_representation_fixture",
                input_digest=INPUT_DIGEST,
                processor_name="fixture_parser",
                processor_version="1",
                processor_config_digest=CONFIG_DIGEST,
                build_identity=BuildIdentity("fixture", "fixture", "c" * 64, "1"),
                policy_id="fixture_policy",
                output_contract_version="1",
            )
            repository.ensure_processing_task_fingerprint(wrong_task)
            attempt_task_id = wrong_task.id
        attempt = ProcessingAttempt(
            id="pat_000000000000000000000001",
            task_fingerprint_id=attempt_task_id,
            started_at=NOW,
            invocation_id="fixture:representation",
        )
        repository.append_processing_attempt(attempt)
        outcome_representation_id = candidate.representation.id
        if mismatch == "outcome_artifact":
            outcome_representation_id = "rep_wrong_artifact"
        created_outcome = _successful_representation_outcome(
            attempt=attempt,
            representation_id=outcome_representation_id,
        )
        reused_attempt = attempt
        if mismatch == "outcome_attempt":
            reused_attempt = ProcessingAttempt(
                id="pat_000000000000000000000002",
                task_fingerprint_id=attempt_task_id,
                started_at=NOW,
                invocation_id="fixture:representation:reused",
            )
            repository.append_processing_attempt(reused_attempt)
        reused_outcome = _successful_representation_outcome(
            attempt=reused_attempt,
            representation_id=outcome_representation_id,
        ).model_copy(update={"output_disposition": OutputDisposition.REUSED})
        provenance = ProvenanceActivity(
            id="prv_000000000000000000000001",
            activity_type="fixture_representation",
            agent="test",
            input_ids=(candidate.representation.document_id,),
            output_ids=(candidate.representation.id,),
            occurred_at=NOW,
        )

        with pytest.raises(ValueError, match="same attempt|expected.*task|representation artifact"):
            repository.commit_document_representation_processing(
                expected_task_fingerprint_id=candidate.representation.processing_task_fingerprint_id,
                bundle=candidate,
                created_provenance_activity=provenance,
                created_outcome=created_outcome,
                reused_outcome=reused_outcome,
            )

        assert repository.get_document_representation(candidate.representation.id) is None
        assert repository.get_provenance_activity(provenance.id) is None
        assert repository.get_processing_attempt_outcome(attempt.id) is None
        assert repository.get_processing_attempt_outcome(reused_attempt.id) is None


def test_representation_ownership_foreign_keys_reject_orphan_records(tmp_path: Path) -> None:
    ledger_path = tmp_path / "ledger.db"
    SQLiteLedgerInitializer(ledger_path).initialize()
    candidate = bundle()

    with pytest.raises(sqlite3.IntegrityError):
        with sqlite_ledger_transaction(ledger_path) as repository:
            repository.save_document_representation(candidate.representation)

    initialize_ledger_with_representation_parent(ledger_path)
    with pytest.raises(sqlite3.IntegrityError):
        with sqlite_ledger_transaction(ledger_path) as repository:
            repository.save_text_view(candidate.text_views[0])
