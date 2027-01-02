"""Source-owned held evidence through the real keyless HP10 writer and existing phase reader."""

import json
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path

import pytest
from kotekomi_adapters import DoclingPdfParserConfig, LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application import (
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    ModelTaskRequest,
    ModelTaskResponse,
    hybrid_paragraph_receipt_from_bytes,
    load_hybrid_pipeline_policy_manifest,
    validate_hybrid_paragraph_receipt,
)
from kotekomi_application.extraction_stage_trace import build_extraction_stage_trace
from kotekomi_application.graph_patch_review_commit import ReviewPatchCommitInput
from kotekomi_application.graph_patch_review_plan import ReviewPatchPlan
from kotekomi_application.hybrid_proposed_changes import HybridProposalLedger
from kotekomi_application.hybrid_standing_facts import (
    StandingFactPlan,
    StandingFactPublicationArchive,
    _content_id,  # pyright: ignore[reportPrivateUsage]
    canonical_standing_fact_plan_bytes,
    load_standing_fact_plan,
    standing_fact_plan_from_bytes,
    validate_assertion_publications,
)
from kotekomi_application.mention_proposer import (
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
)
from kotekomi_application.standing_fact_implicit_evidence import ImplicitProductEvidence
from kotekomi_domain import (
    Actor,
    Assertion,
    Organization,
    ProposedAssertion,
    ProposedChange,
    ReviewStatus,
)
from kotekomi_domain.models import JsonValue
from kotekomi_pipelines import cli, ingestion_workflow
from kotekomi_pipelines.event_review_workflow import (
    validate_event_proposal_acceptance,
    validate_event_proposals_acceptance,
)
from kotekomi_pipelines.hybrid_document_ingestion import (
    _FixtureMentionProposer,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    choose_held_fixture_subject,
    dependency_analysis,
    install_ingestion_analysis_fixtures,
    install_ingestion_fixtures,
    write_fixture_ingestion_config,
)
from packages.pipelines.tests.test_quoted_subject_review import QuotationPdfParser

SOURCE = "Mira announced Beacon, an AI service for local clinics."
VALUE = "an AI service for local clinics"
STAGE = "implicit_nominal_candidate_evidence"
ROWS = [
    ("Mira", "PROPN", "nsubj", 2),
    ("announced", "VERB", "root", 0),
    ("Beacon", "PROPN", "obj", 2),
    (",", "PUNCT", "punct", 7),
    ("an", "DET", "det", 7),
    ("AI", "NOUN", "compound", 7),
    ("service", "NOUN", "appos", 3),
    ("for", "ADP", "case", 10),
    ("local", "ADJ", "amod", 10),
    ("clinics", "NOUN", "nmod", 7),
    (".", "PUNCT", "punct", 2),
]


class AppositionAnalyzer(ChosenAnalyzer):
    def __init__(
        self,
        source: str,
        rows: list[tuple[str, str, str, int]],
        lemma: str,
        *,
        verb_lemmas: dict[str, str] | None = None,
    ) -> None:
        super().__init__()
        self.source = source
        self.rows = rows
        self.lemma = lemma
        self.verb_lemmas = verb_lemmas or {}

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        if request.source_text != self.source:
            return super().analyze(request)
        value = dependency_analysis(request.source_text, self.rows, self.lemma)
        if not self.verb_lemmas:
            return value
        return replace(
            value,
            tokens=tuple(
                replace(token, lemma=self.verb_lemmas[token.text])
                if token.text in self.verb_lemmas
                else token
                for token in value.tokens
            ),
        )


def _install_apposition_source(
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    names: tuple[str, ...],
    *,
    kinds: dict[str, str] | None = None,
    paragraph_texts: tuple[str, ...] | None = None,
) -> None:
    def parser(_: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser(source, paragraph_texts)

    def propose(_: _FixtureMentionProposer, request: MentionProposalInput) -> MentionProposalBatch:
        return _FixtureMentionProposer.batch(
            tuple(
                MentionProposal(
                    segment.label,
                    name,
                    segment.exact_text.index(name),
                    segment.exact_text.index(name) + len(name),
                    ((kinds or {}).get(name, "organization"),),
                    0.98,
                )
                for segment in request.source_segments
                for name in names
                if name in segment.exact_text
            ),
        )

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)


@pytest.mark.parametrize("kind", ("product", "person"))
def test_keyless_apposition_replays_as_blocked_standing_phase_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    analyzer = AppositionAnalyzer(SOURCE, ROWS, "announce")
    install_ingestion_analysis_fixtures(monkeypatch, analyzer=analyzer)
    _install_apposition_source(monkeypatch, SOURCE, ("Beacon",))
    previous = FixtureModelTaskRuntime.run_model_task
    tasks: list[str] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        tasks.append(task.task_type)
        if (
            task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and b"candidate_text: Beacon" in task.rendered_input
        ):
            return replace(
                reply,
                raw_output=(
                    b"referentiality: specific_entity\ncontextual_kind: "
                    + kind.encode()
                    + b"\ndiscourse_role: participant\nsupport: s1\n"
                ),
            )
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    config = write_fixture_ingestion_config(tmp_path)
    err = StringIO()
    outcome = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/product-apposition",
        stdout=StringIO(),
        stderr=err,
    )
    assert outcome.ingestion_code == 0, err.getvalue()
    assert outcome.ingestion_run_id is not None
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    (source_receipt,) = (state / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(source_receipt.read_bytes())
    stage = next(item for item in receipt.stages if item.stage_id.value == "hp10_standing_facts")
    assert stage.output_id is not None and stage.output_sha256 is not None
    plan_bytes = archive.read_standing_fact_plan(stage.output_id)
    plan = standing_fact_plan_from_bytes(plan_bytes)
    implicit = tuple(t for t in plan.traces if t.stage_id == STAGE)
    if kind == "person":
        assert not implicit
        return
    assert len(implicit) == 1, "normal HP10 writer lost its held source nomination"
    (trace,) = implicit
    assert trace.status.value == "blocked"
    assert trace.execution_record_ids == () and trace.parent_trace_ids == ()
    assert trace.diagnostics == ("scope_unresolved",)
    evidence = ImplicitProductEvidence.model_validate(trace.output)
    assert evidence.subject.text == "Beacon"
    assert evidence.value.text == VALUE
    assert evidence.support.text == SOURCE
    assert trace.output["relation_hypothesis"] == "classification"
    for key in (
        "relation_source_span",
        "identity_id",
        "speaker",
        "reference_time",
        "polarity",
        "modality",
    ):
        assert trace.output[key] is None
    assert trace.output["qualification_eligible"] is False
    assert not plan.propositions and not plan.qualifications and not plan.proposed_changes
    assert "hybrid_standing_fact_qualification" not in tasks
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert not ledger.list_assertions() and not ledger.list_identity_occurrences()
        assert load_standing_fact_plan(plan.id, ledger, archive) == plan

        manifest = load_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id, archive)
        (work,) = manifest.work_items
        read_parent = archive.read_hybrid_proposal_plan
        parent_reads: list[str] = []

        def observe_parent(plan_id: str) -> bytes:
            parent_reads.append(plan_id)
            return read_parent(plan_id)

        with monkeypatch.context() as observer:
            observer.setattr(archive, "read_hybrid_proposal_plan", observe_parent)
            assert (
                validate_hybrid_paragraph_receipt(receipt, manifest, work, ledger, archive).receipt
                == receipt
            )
        # Read the stage bytes and replay their lineage once for both HP-7 and HP-10.
        assert parent_reads == [plan.parent_plan_id, plan.parent_plan_id]
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "ingestions",
                "paragraph",
                outcome.ingestion_run_id,
                "--node",
                receipt.paragraph_node_id,
                "--phase",
                stage.stage_id.value,
                "--artifact-id",
                plan.id,
                "--sha256",
                stage.output_sha256,
                "--trace-id",
                trace.id,
                "--format",
                "json",
            ]
        )
        == 0
    )
    readback = json.loads(capsys.readouterr().out)
    assert readback["binding"] == "receipt"
    assert readback["evidence"] == trace.model_dump(mode="json")
    assert archive.read_standing_fact_plan(plan.id) == plan_bytes

    # A new, internally hashed plan cannot substitute another View or a truncated value.
    for field in ("view", "beneficiary"):
        trace_input = trace.input
        trace_output = dict(trace.output)
        if field == "view":
            trace_input = {**trace.input, "text_view_digest": "0" * 64}
        else:
            truncated = "an AI service"
            start = evidence.value.start
            value: dict[str, JsonValue] = {
                "start": start,
                "end": start + len(truncated),
                "text": truncated,
            }
            trace_output["value"] = value
        invalid = build_extraction_stage_trace(
            trace_run_id=trace.trace_run_id,
            ordinal=0,
            stage_id=trace.stage_id,
            stage_version=trace.stage_version,
            producer_id=trace.producer_id,
            source_segment_id=trace.source_segment_id,
            source_text_sha256=trace.source_text_sha256,
            input_record_ids=trace.input_record_ids,
            configuration=trace.configuration,
            input_payload=trace_input,
            output_payload=trace_output,
            status=trace.status,
            diagnostics=trace.diagnostics,
        )
        payload = plan.model_dump(mode="json", exclude={"id"})
        payload["traces"] = [
            t.model_dump(mode="json")
            for t in sorted(
                (invalid if t.id == trace.id else t for t in plan.traces), key=lambda t: t.id
            )
        ]
        tampered = StandingFactPlan.model_validate_json(
            json.dumps({"id": _content_id("sfp", payload), **payload})
        )
        tampered_bytes = canonical_standing_fact_plan_bytes(tampered)
        archive.put_standing_fact_plan(tampered, tampered_bytes, sha256(tampered_bytes).hexdigest())
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            with pytest.raises(ValueError, match="implicit product evidence is stale"):
                load_standing_fact_plan(tampered.id, ledger, archive)


def seed_organization_class_association_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> tuple[Path, set[str]]:
    """Run ordinary deterministic ingestion before any review decision."""
    source = "Mira encouraged Beacon, a rail operator associated with Riley, to open a depot."
    rows = [
        ("Mira", "PROPN", "nsubj", 2),
        ("encouraged", "VERB", "root", 0),
        ("Beacon", "PROPN", "obj", 2),
        (",", "PUNCT", "punct", 7),
        ("a", "DET", "det", 7),
        ("rail", "NOUN", "compound", 7),
        ("operator", "NOUN", "appos", 3),
        ("associated", "VERB", "acl", 7),
        ("with", "ADP", "case", 10),
        ("Riley", "PROPN", "obl", 8),
        (",", "PUNCT", "punct", 13),
        ("to", "PART", "mark", 13),
        ("open", "VERB", "advcl", 2),
        ("a", "DET", "det", 15),
        ("depot", "NOUN", "obj", 13),
        (".", "PUNCT", "punct", 2),
    ]
    analyzer = AppositionAnalyzer(source, rows, "encourage")
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb=("encouraged", "open"), subjects=("Beacon",)
    )
    # Earlier occurrences force the ordinary document reconciliation to carry
    # canonical identities into both separately qualified Standing Facts.
    _install_apposition_source(
        monkeypatch, "Beacon met Riley. " + source, ("Beacon", "Riley"), kinds={"Riley": "person"}
    )
    previous = FixtureModelTaskRuntime.run_model_task
    hypotheses: set[str] = set()

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if (
            task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and b"candidate_text: Riley" in task.rendered_input
        ):
            return replace(
                reply,
                raw_output=(
                    b"referentiality: specific_entity\ncontextual_kind: person\n"
                    b"discourse_role: actor\nsupport: s1\n"
                ),
            )
        if (
            task.execution_spec.schema_id == "event_verb_role_text_v1"
            and b'Marked verb as a JSON string:\n"associated"' in task.rendered_input
        ):
            return replace(reply, raw_output=b"S")
        if (
            task.task_type == "hybrid_standing_fact_proposal"
            and b"associated" in task.rendered_input
        ):
            # Deliberately overrun the relation into the independently bound object.
            return replace(reply, raw_output=b"fact: c1 | o7-o9 | entity | c2")
        if task.task_type == "hybrid_standing_fact_qualification":
            (line,) = [
                line
                for line in task.rendered_input.decode().splitlines()
                if line.startswith("complete_proposition_json: ")
            ]
            hypotheses.add(json.loads(line.split(": ", 1)[1]))
            return replace(
                reply, raw_output=b"outcome: supported_standing_fact\nreason: Fixture source."
            )
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    config = write_fixture_ingestion_config(tmp_path)
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "ingest",
                str(PDF_FIXTURE),
                "--url",
                "https://example.test/organization-apposition",
            ]
        )
        == 0
    )
    return config, hypotheses


def test_organization_class_and_association_publish_as_distinct_pending_assertions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    config, hypotheses = seed_organization_class_association_fixture(tmp_path, monkeypatch)
    assert capsys.readouterr().err == ""
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    (path,) = (state / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(path.read_bytes())
    stage = receipt.stages[-1]
    assert stage.output_id is not None and stage.output_sha256 is not None
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (ingestion,) = ledger.list_ingestion_runs()
        plan = load_standing_fact_plan(stage.output_id, ledger, archive)
        (classification,) = [draft for draft in plan.drafts if draft.implicit_classification]
        (association,) = [draft for draft in plan.drafts if draft.rebound_relation_selector]
        assert (classification.subject_text, classification.object_text) == (
            "Beacon",
            "a rail operator",
        )
        assert classification.relation_start is classification.relation_end is None
        assert association.relation_label == "associated with"
        assert classification.subject_candidate_id == association.subject_candidate_id
        assert hypotheses == {
            "The source describes Beacon as a rail operator.",
            "The source describes Beacon as associated with Riley.",
        }
        assert len(plan.propositions) == len(plan.qualifications) == len(plan.nli_observations) == 2
        assert {decision.disposition.value for decision in plan.decisions} == {"proposed"}
        manifest = load_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id, archive)
        (work,) = manifest.work_items
        assert (
            validate_hybrid_paragraph_receipt(receipt, manifest, work, ledger, archive).receipt
            == receipt
        )
        pending = [
            change
            for change in ledger.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
        ]
        claims = {
            record.relation_label: (change, record)
            for change in pending
            for record in (
                ProposedAssertion.model_validate_json(json.dumps(change.proposed_json["record"])),
            )
        }
        assert set(claims) == {"classification", "associated with"}
        from kotekomi_application.committed_graph_delta import read_committed_graph_prefix

        graph = read_committed_graph_prefix(ingestion.id, ledger, archive)
        standing = {
            item.relation_label: item for item in graph.qualified_standing_fact_neighborhoods
        }
        assert set(standing) == {"classification", "associated with"}
        from kotekomi_application.graph_patch_review import build_review_patch_board

        board = build_review_patch_board(ingestion.id, ledger, archive)
        patches = [patch for patch in board.patches if patch.source_kind == "standing_fact"]
        assert len(patches) == 2
        association_proof = next(
            proof
            for patch in patches
            for proof in patch.proofs
            if proof.parent_proposal_id == standing["associated with"].assertion_proposal_id
        )
        assert association_proof.source_relation is not None
        expression = standing["associated with"].relation_expression
        assert expression is not None
        assert (
            association_proof.source_relation.start_char,
            association_proof.source_relation.end_char,
            association_proof.source_relation.exact_text,
        ) == (expression.start, expression.end, expression.text)
        implicit_proof = next(
            proof
            for patch in patches
            for proof in patch.proofs
            if proof.parent_proposal_id == standing["classification"].assertion_proposal_id
        )
        assert implicit_proof.source_relation is None
        assert implicit_proof.literal_object_source is not None
        assert implicit_proof.literal_object_source.exact_text == "a rail operator"
        assert all(len(patch.root_proposal_ids) == 1 for patch in patches)
        assert set(patches[0].dependency_proposal_ids) & set(patches[1].dependency_proposal_ids)
        assert len({member.proposal_id for member in board.members}) == len(board.members)
        assert not ledger.list_assertions()
        from datetime import UTC, datetime

        from kotekomi_application.graph_patch_review_plan import (
            ReviewPatchPlanInput,
            plan_review_patch,
        )

        chosen = patches[0]
        proof = chosen.proofs[0]
        request = ReviewPatchPlanInput(
            ingestion_run_id=ingestion.id,
            patch_id=chosen.id,
            proof_proposal_id=proof.proposal_id,
            expected_revision_sha256=board.revision_sha256,
            reviewer="fixture",
            reviewed_at=datetime(2026, 12, 29, tzinfo=UTC),
            canonical_predicate="fixture_predicate",
        )
        plan_validator = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        preview = plan_review_patch(request, ledger, archive, plan_validator)
        implicit_patch = next(p for p in patches if implicit_proof in p.proofs)
        implicit_preview = plan_review_patch(
            request.model_copy(
                update={
                    "patch_id": implicit_patch.id,
                    "proof_proposal_id": implicit_proof.proposal_id,
                    "canonical_predicate": None,
                }
            ),
            ledger,
            archive,
            plan_validator,
        )
        implicit_record = Assertion.model_validate_json(
            json.dumps(implicit_preview.operations[-1].accepted_record)
        )
        assert implicit_record.source_relation is None
        assert implicit_record.literal_object_source == implicit_proof.literal_object_source
        assert implicit_record.predicate is None
        assert preview == plan_review_patch(request, ledger, archive, plan_validator)
        assert preview.operations[-1].proposal_id == proof.proposal_id
        assert {op.proposal_id for op in preview.operations} == {
            proof.proposal_id,
            *proof.dependency_proposal_ids,
        }
        assert all(op.action == "approve" for op in preview.operations)
        assert preview.read_preconditions
        assert any(read.value_sha256 is None for read in preview.read_preconditions)
        assert any(
            read.method == "get_evidence_validation_attempt" for read in preview.read_preconditions
        )
        assert all(op.current_review_status == ReviewStatus.PENDING for op in preview.operations)
        assert not ledger.list_actors() and not ledger.list_organizations()
        with pytest.raises(ValueError, match="exact active source proof"):
            plan_review_patch(
                request.model_copy(update={"proof_proposal_id": patches[1].proofs[0].proposal_id}),
                ledger,
                archive,
                plan_validator,
            )
        assert not ledger.list_assertions()
        with pytest.raises(ValueError, match="revision"):
            plan_review_patch(
                request.model_copy(update={"expected_revision_sha256": "0" * 64}),
                ledger,
                archive,
                plan_validator,
            )
        # Pure projection controls: new proofs may share the exact semantic
        # root, but no inferred approval transfer or cross-source clustering.
        from kotekomi_application.document_entity_reconciliation import document_proposed_change_id
        from kotekomi_application.graph_patch_review import (
            _project_board,  # pyright: ignore[reportPrivateUsage]
        )
        from kotekomi_application.hybrid_proposed_changes import PlannedProposedChange

        actual = {
            member.proposal_id: ledger.get_proposed_change(member.proposal_id)
            for member in board.members
        }
        assert all(change is not None for change in actual.values())
        actual = {key: change for key, change in actual.items() if change is not None}
        planned = tuple(
            PlannedProposedChange(
                id=change.id,
                proposed_json=change.proposed_json,
                source_id=str(change.source_id),
                document_id=str(change.document_id),
                provenance_activity_id=str(change.provenance_activity_id),
            )
            for change in actual.values()
        )
        shared = next(
            iter(set(patches[0].dependency_proposal_ids) & set(patches[1].dependency_proposal_ids))
        )
        for status in (ReviewStatus.APPROVED, ReviewStatus.REJECTED):
            reviewed = {
                **actual,
                shared: actual[shared].model_copy(update={"review_status": status}),
            }
            _, held_patches = _project_board(planned, reviewed, graph)
            assert all(
                p.status == "held" and f"dependency_{status.value}:{shared}" in p.blocked_reasons
                for p in held_patches
                if shared in p.dependency_proposal_ids
            )
        class_root = next(
            patch
            for patch in patches
            if patch.proofs[0].parent_proposal_id
            == standing["classification"].assertion_proposal_id
        )
        original_change = next(
            change for change in planned if change.id == class_root.root_proposal_ids[0]
        )
        alternate_parent = "pcg_" + "d" * 24
        alternate_body = json.loads(json.dumps(original_change.proposed_json))
        alternate_body["identity_reconciliation"]["parent_proposed_change_id"] = alternate_parent
        alternate_body["hybrid_lineage"]["model_run_ids"] = ["mrn_" + "a" * 24]
        alternate = PlannedProposedChange(
            id=document_proposed_change_id(original_change.provenance_activity_id, alternate_body),
            proposed_json=alternate_body,
            source_id=original_change.source_id,
            document_id=original_change.document_id,
            provenance_activity_id=original_change.provenance_activity_id,
        )
        alternate_actual = actual[original_change.id].model_copy(
            update={"id": alternate.id, "proposed_json": alternate_body}
        )
        origin = standing["classification"]
        (delta,) = graph.deltas
        raw = next(
            ref for ref in delta.planned_records if ref.proposal_id == origin.assertion_proposal_id
        )
        more_proof = graph.model_copy(
            update={
                "deltas": (
                    delta.model_copy(
                        update={
                            "planned_records": (
                                *delta.planned_records,
                                raw.model_copy(update={"proposal_id": alternate_parent}),
                            )
                        }
                    ),
                ),
                "qualified_standing_fact_neighborhoods": (
                    *graph.qualified_standing_fact_neighborhoods,
                    origin.model_copy(update={"assertion_proposal_id": alternate_parent}),
                ),
            }
        )
        alt_members, alt_patches = _project_board(
            (*planned, alternate), {**actual, alternate.id: alternate_actual}, more_proof
        )
        assert len(alt_members) == len(board.members) + 1 and len(alt_patches) == len(board.patches)
        (grouped,) = [patch for patch in alt_patches if alternate.id in patch.root_proposal_ids]
        assert grouped.id == class_root.id and set(grouped.root_proposal_ids) == {
            original_change.id,
            alternate.id,
        }
        assert {proof.proposal_id for proof in grouped.proofs} == {original_change.id, alternate.id}
        assert len({proof.proposed_body_sha256 for proof in grouped.proofs}) == 2
        assert not ledger.list_assertions()
        class_neighborhood = standing["classification"]
        association_neighborhood = standing["associated with"]
        assert class_neighborhood.subject == association_neighborhood.subject
        assert class_neighborhood.subject.span.text == "Beacon"
        assert class_neighborhood.subject.provisional_entity_id is not None
        assert class_neighborhood.object.span.text == "a rail operator"
        assert class_neighborhood.object.provisional_entity_id is None
        assert class_neighborhood.object.record_id is None
        assert class_neighborhood.object.binding_status == "literal"
        assert class_neighborhood.subject.binding_status == "exact_occurrence"
        assert class_neighborhood.relation_expression is None
        assert association_neighborhood.relation_expression is not None
        assert association_neighborhood.relation_expression.text == "associated with"
        assert association_neighborhood.object.span.text == "Riley"
        assert association_neighborhood.object.provisional_entity_id is not None
        assert association_neighborhood.object.binding_status == "exact_occurrence"
        assert class_neighborhood.role_title is association_neighborhood.role_title is None
        # A qualified source report is not authority to guess a missing local
        # role binding. Remove only the exact retained object member in this
        # disposable read control; the literal witness remains intact.
        from kotekomi_application.committed_graph_delta import (
            _project_qualified_standing_fact_neighborhoods,  # pyright: ignore[reportPrivateUsage]
        )
        from kotekomi_application.hybrid_standing_facts import qualified_standing_fact_members

        qualified = qualified_standing_fact_members(plan)
        for member in qualified:
            for substitute in (None, "cpr_" + "f" * 24):
                body = json.loads(json.dumps(member.assertion.proposed_json))
                if substitute is None:
                    body["hybrid_lineage"].pop("standing_fact_complete_proposition_id")
                else:
                    body["hybrid_lineage"]["standing_fact_complete_proposition_id"] = substitute
                altered = member.assertion.model_copy(update={"proposed_json": body})
                bad_plan = plan.model_copy(
                    update={
                        "proposed_changes": tuple(
                            altered if item.id == member.assertion.id else item
                            for item in plan.proposed_changes
                        )
                    }
                )
                with pytest.raises(ValueError, match="Standing Fact member differs"):
                    qualified_standing_fact_members(bad_plan)
        (delta,) = graph.deltas
        identity_without_object = delta.identity.model_copy(
            update={
                "mentions": tuple(
                    row
                    for row in delta.identity.mentions
                    if row.mention_id != association_neighborhood.object.mention_id
                )
            }
        )
        held = {
            item.relation_label: item
            for item in _project_qualified_standing_fact_neighborhoods(
                qualified_standing_fact_members(plan), identity_without_object, ledger
            )
        }
        assert held["classification"] == class_neighborhood
        assert held["associated with"].object.span == association_neighborhood.object.span
        assert held["associated with"].object.binding_status == "identity_held"
        assert held["associated with"].object.record_id is None
        assert held["associated with"].object.provisional_entity_id is None
        cls, class_record = claims["classification"]
        assert cls.review_status is ReviewStatus.PENDING and not ledger.list_assertions()
        assert class_record.object_value == "a rail operator"
        assert class_record.subject_entity_id == claims["associated with"][1].subject_entity_id
        validate = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        validate(cls)
        assoc, association_record = claims["associated with"]
        rebind = assoc.proposed_json["identity_reconciliation"]
        assert isinstance(rebind, dict) and rebind["rewritten_record_ids"]
        parent = next(
            change
            for change in plan.proposed_changes
            if change.id == rebind["parent_proposed_change_id"]
        )
        assert parent.proposed_json["stable_label"] != association_record.id
        validate(assoc)
        # One cold snapshot may prove both exact members without rebuilding
        # their shared HP9 parent graph separately.
        from kotekomi_application import document_entity_reconciliation as hp9

        replay = hp9._replay_document_preview  # pyright: ignore[reportPrivateUsage]
        replayed_preview_ids: list[str] = []

        def count_replay(
            preview_id: str,
            ledger: HybridProposalLedger,
            archive: StandingFactPublicationArchive | hp9.DocumentEntityReconciliationArchive,
        ):
            replayed_preview_ids.append(preview_id)
            return replay(preview_id, ledger, archive)

        with monkeypatch.context() as observe:
            observe.setattr(hp9, "_replay_document_preview", count_replay)
            for _ in range(2):
                replayed_preview_ids.clear()
                validate_event_proposals_acceptance(
                    state / "kotekomi.db", state / "archive", (cls.id, assoc.id)
                )
                assert replayed_preview_ids == [rebind["preview_id"]]
            replayed_preview_ids.clear()
            validate(cls)
            validate(assoc)
            assert replayed_preview_ids == [rebind["preview_id"]] * 2
            replayed_preview_ids.clear()
            with pytest.raises(ValueError, match="requested proposal is absent"):
                validate_event_proposals_acceptance(
                    state / "kotekomi.db", state / "archive", (cls.id, "pcg_missing")
                )
            assert not replayed_preview_ids
        # Reopen the exact pre-HP9 body for the existing standalone lexical
        # contract; it is a test-only candidate, never saved or accepted.
        standalone = ProposedChange.model_validate(
            {
                **parent.model_dump(mode="python"),
                "created_at": assoc.created_at,
                "updated_at": assoc.updated_at,
            }
        )
        validate(standalone)
        for field in (
            "source",
            "parent",
            "preview",
            "rebind",
            "record",
            "relation",
            "missing_reconciliation",
        ):
            data = json.loads(json.dumps(assoc.proposed_json))
            altered = assoc
            if field == "source":
                altered = assoc.model_copy(update={"source_id": "src_foreign"})
            elif field == "parent":
                data["identity_reconciliation"]["parent_proposed_change_id"] = "pcg_" + "0" * 24
            elif field == "preview":
                data["identity_reconciliation"]["preview_id"] = "erp_" + "0" * 24
            elif field == "rebind":
                data["identity_reconciliation"]["rewritten_record_ids"] = {}
            elif field == "record":
                data["record"] = parent.proposed_json["record"]
            elif field == "relation":
                data["record"]["relation_label"] = "encouraged"
            else:
                del data["identity_reconciliation"]
            if field != "source":
                altered = assoc.model_copy(update={"proposed_json": data})
            with pytest.raises(ValueError, match="Standing Fact proposal no longer matches"):
                validate_assertion_publications((cls, altered), ledger, archive)
        data = json.loads(json.dumps(standalone.proposed_json))
        data["record"]["relation_label"] = "encouraged"
        with pytest.raises(ValueError, match="Standing Fact proposal no longer matches"):
            validate(standalone.model_copy(update={"proposed_json": data}))
        assert not ledger.list_assertions()
        for field in ("source", "proof", "claim", "preview"):
            data = json.loads(json.dumps(cls.proposed_json))
            altered = cls
            if field == "source":
                altered = cls.model_copy(update={"source_id": "src_foreign"})
            elif field == "proof":
                data["hybrid_lineage"]["implicit_classification"]["linguistic_trace_id"] = (
                    "xst_" + "0" * 24
                )
            elif field == "claim":
                data["record"]["object_value"] = "a port operator"
            else:
                data["identity_reconciliation"]["preview_id"] = "erp_" + "0" * 24
            if field != "source":
                altered = cls.model_copy(update={"proposed_json": data})
            with pytest.raises(ValueError):
                validate_assertion_publications((assoc, altered), ledger, archive)
        (trace,) = [
            item
            for item in plan.traces
            if item.stage_id == "hybrid_standing_fact_qualification"
            and classification.id in item.input_record_ids
        ]
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "ingestions",
                "paragraph",
                ingestion.id,
                "--node",
                receipt.paragraph_node_id,
                "--phase",
                stage.stage_id.value,
                "--artifact-id",
                plan.id,
                "--sha256",
                stage.output_sha256,
                "--trace-id",
                trace.id,
                "--format",
                "json",
            ]
        )
        == 0
    )
    cold = json.loads(capsys.readouterr().out)
    assert cold["binding"] == "receipt" and cold["evidence"] == trace.model_dump(mode="json")
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "review",
                "list",
                "--run",
                ingestion.id,
                "--format",
                "json",
            ]
        )
        == 0
    )
    queue = json.loads(capsys.readouterr().out)
    assert cls.id in {item["proposed_change_id"] for item in queue["items"]}
    ledger_digest = sha256((state / "kotekomi.db").read_bytes()).hexdigest()
    assert request.canonical_predicate is not None
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "review",
                "plan",
                "--run",
                ingestion.id,
                "--patch",
                request.patch_id,
                "--proof",
                request.proof_proposal_id,
                "--revision",
                request.expected_revision_sha256,
                "--reviewer",
                request.reviewer,
                "--reviewed-at",
                request.reviewed_at.isoformat(),
                "--canonical-predicate",
                request.canonical_predicate,
            ]
        )
        == 0
    )
    assert json.loads(capsys.readouterr().out) == preview.model_dump(mode="json")
    assert sha256((state / "kotekomi.db").read_bytes()).hexdigest() == ledger_digest
    from datetime import UTC, datetime

    from kotekomi_application import ReviewProposedChangeInput
    from kotekomi_application.proposed_change_review import (
        approve_proposed_change,
        reject_proposed_change,
    )

    # Establish an already-approved shared prerequisite with the existing
    # ordinary acceptance command, only in this disposable test Ledger.
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        approval = approve_proposed_change(
            ReviewProposedChangeInput(shared, "fixture-prior", datetime.now(UTC)), ledger
        )
        plan_validator = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        reused_board = build_review_patch_board(ingestion.id, ledger, archive)
        (reusable_patch,) = [p for p in reused_board.patches if p.id == request.patch_id]
        assert reusable_patch.status == "ready"
        assert reusable_patch.proofs[0].blocked_reasons == ()
        request2 = request.model_copy(
            update={"expected_revision_sha256": reused_board.revision_sha256}
        )
        with pytest.raises(ValueError, match="revision"):
            plan_review_patch(request, ledger, archive, plan_validator)
        reused = plan_review_patch(request2, ledger, archive, plan_validator)
        (reuse,) = [op for op in reused.operations if op.action == "reuse_accepted"]
        assert reuse.proposal_id == shared
        assert reuse.approval_provenance.id == approval.provenance_activity_id
        assert reuse.proposed_transition is None
        assert not ledger.list_assertions()
        assert any(
            read.method == "list_provenance_activities_for_input"
            for read in reused.read_preconditions
        )
        # Change accepted dependency body without changing its old approval receipt.
        record = ledger.get_organization(reuse.record_id)
        assert record is not None
        ledger.save_organization(record.model_copy(update={"name": "Different organization"}))
        changed = build_review_patch_board(ingestion.id, ledger, archive)
        (changed_patch,) = [p for p in changed.patches if p.id == request.patch_id]
        assert changed_patch.status == "held"
        assert changed_patch.proofs[0].blocked_reasons == (f"dependency_approved:{shared}",)
        with pytest.raises(ValueError, match="Selected proof is held"):
            plan_review_patch(
                request2.model_copy(update={"expected_revision_sha256": changed.revision_sha256}),
                ledger,
                archive,
                plan_validator,
            )
        ledger.save_organization(record)

    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        reject_proposed_change(
            ReviewProposedChangeInput(cls.id, "fixture-review", datetime.now(UTC)), ledger
        )
        reviewed = ledger.get_proposed_change(cls.id)
        assert reviewed is not None and reviewed.review_status is ReviewStatus.REJECTED
        # Commit-time graph remains historical; no new truth or review authority.
        assert read_committed_graph_prefix(ingestion.id, ledger, archive) == graph
        assert not ledger.list_assertions()
        current = build_review_patch_board(ingestion.id, ledger, archive)
        (association_patch,) = [
            patch
            for patch in current.patches
            if any(
                proof.parent_proposal_id == standing["associated with"].assertion_proposal_id
                for proof in patch.proofs
            )
        ]
        (proof,) = association_patch.proofs
        assert association_patch.status == "ready"
        association_preview = plan_review_patch(
            request.model_copy(
                update={
                    "patch_id": association_patch.id,
                    "proof_proposal_id": proof.proposal_id,
                    "expected_revision_sha256": current.revision_sha256,
                    "canonical_predicate": None,
                }
            ),
            ledger,
            archive,
            validate_event_proposal_acceptance(state / "kotekomi.db", state / "archive", ledger),
        )
    _commit_literal_review_fixture(
        association_preview, config, state / "kotekomi.db", tmp_path, capsys
    )
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (saved,) = ledger.list_assertions()
        assert saved.source_relation == association_proof.source_relation
        assert saved.relation_text == "associated with"
        assert saved.source_relation is not None
        target = ledger.get_evidence_target(saved.source_relation.evidence_target_id)
        assert target is not None and saved.source_relation.matches(target)
        from kotekomi_application.proposed_change_review import require_assertion_evidence_target

        shifted = saved.source_relation.model_copy(
            update={
                "start_char": saved.source_relation.start_char + 1,
                "end_char": saved.source_relation.end_char + 1,
            }
        )
        with pytest.raises(ValueError, match="differs from its exact EvidenceTarget"):
            require_assertion_evidence_target(
                saved.model_copy(update={"source_relation": shifted}), target
            )
        assert saved.qualified_event_id is None and not ledger.list_events()
        assert read_committed_graph_prefix(ingestion.id, ledger, archive) == graph


@pytest.mark.parametrize(("supported", "wrong_kind"), [(True, False), (False, False), (True, True)])
def test_direct_event_support_reaches_a_pending_assertion_without_acceptance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    supported: bool,
    wrong_kind: bool,
) -> None:
    """Normal ingestion reuses the named identity, evidence, exact object and time."""
    source = "In June 2024, Mira announced Beacon, an AI service for local clinics."
    rows = [
        ("In", "ADP", "case", 2),
        ("June", "PROPN", "obl", 6),
        ("2024", "NUM", "nmod:unmarked", 2),
        (",", "PUNCT", "punct", 2),
        ("Mira", "PROPN", "nsubj", 6),
        ("announced", "VERB", "root", 0),
        ("Beacon", "PROPN", "obj", 6),
        (",", "PUNCT", "punct", 11),
        ("an", "DET", "det", 11),
        ("AI", "NOUN", "compound", 11),
        ("service", "NOUN", "appos", 7),
        ("for", "ADP", "case", 14),
        ("local", "ADJ", "amod", 14),
        ("clinics", "NOUN", "nmod", 11),
        (".", "PUNCT", "punct", 6),
    ]
    analyzer = AppositionAnalyzer(source, rows, "announce")
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb="announced", subjects=("Mira",)
    )
    _install_apposition_source(monkeypatch, source, ("Mira", "Beacon"))
    previous = FixtureModelTaskRuntime.run_model_task
    judgments: list[str] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if (
            wrong_kind
            and task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and b"candidate_text: Mira" in task.rendered_input
        ):
            return replace(
                reply,
                raw_output=(
                    b"referentiality: specific_entity\ncontextual_kind: person\n"
                    b"discourse_role: actor\nsupport: s1\n"
                ),
            )
        if task.task_type == "hybrid_semantic_source_support":
            judgments.append(task.rendered_input.decode())
            value = b"directly_supported" if supported else b"ambiguous"
            return replace(reply, raw_output=b"outcome: " + value + b"\nreason: Fixture source.")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    config = write_fixture_ingestion_config(tmp_path)
    err = StringIO()
    from kotekomi_application.committed_graph_delta import (
        CommittedGraphPrefix,
        canonical_committed_graph_delta_bytes,
        open_committed_graph_fold,
        read_committed_graph_prefix,
    )
    from kotekomi_application.ingestion_inspection import HybridParagraphProgress

    visible: list[CommittedGraphPrefix] = []

    def paragraph_committed(progress: HybridParagraphProgress) -> None:
        with sqlite_ledger_transaction(tmp_path / "state/kotekomi.db", create=False) as ledger:
            run = ledger.get_ingestion_run(progress.checkpoint.ingestion_run_id)
            assert run is not None and run.ingestion_change_set_id is None
            visible.append(
                read_committed_graph_prefix(
                    run.id, ledger, LocalArchiveStore(tmp_path / "state/archive")
                )
            )

    outcome = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/direct-event",
        paragraph_progress=paragraph_committed,
        stdout=StringIO(),
        stderr=err,
    )
    assert outcome.ingestion_code == 0, err.getvalue()
    assert outcome.ingestion_run_id is not None and len(judgments) == (0 if wrong_kind else 1)
    if not wrong_kind:
        assert "Mira announced Beacon, an AI service for local clinics" in judgments[0]
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    (receipt_file,) = (state / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(receipt_file.read_bytes())
    stage = next(item for item in receipt.stages if item.stage_id.value == "hp6_event_semantics")
    assert stage.output_id is not None
    _, preview = archive.read_hybrid_event_semantics_preview(stage.output_id)
    from kotekomi_application.document_entity_reconciliation import (
        project_qualified_event_subject_links,
    )

    (document_plan,) = (state / "archive" / "extraction" / "document-proposal-plans").glob("*.json")
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        initial = tuple(ledger.list_proposed_changes())
        links = project_qualified_event_subject_links(document_plan.stem, ledger, archive)
        assert links == project_qualified_event_subject_links(document_plan.stem, ledger, archive)
        assert tuple(ledger.list_proposed_changes()) == initial
        assert not ledger.list_assertions() and not ledger.list_events()
    (first_prefix,) = visible
    (first_delta,) = first_prefix.deltas
    assert first_delta.event_drafts
    assert first_delta.stages and first_delta.planned_records
    assert len(first_delta.qualified_subject_edges) == (1 if supported and not wrong_kind else 0)
    assert len(first_prefix.qualified_event_neighborhoods) == (
        1 if supported and not wrong_kind else 0
    )
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert (
            read_committed_graph_prefix(outcome.ingestion_run_id, ledger, archive) == first_prefix
        )
    if supported and not wrong_kind:
        (link,) = links
        assert link.status.value == "pending"
        assert link.assertion.relation_label == "announce"
        assert link.assertion.object_value == "Beacon, an AI service for local clinics"
        assert link.subject_occurrence.evidence.exact_text == "Mira"
        assert link.subject_identity.reconciled_record_id == link.assertion.subject_entity_id
        assert link.event_mention.support_evidence_target_id == link.support.id
        assert link.assertion.evidence_target_ids == (link.support.id,)
        assert (
            link.source_grounded_event_id == preview.direct_assessments[0].source_grounded_event_id
        )
        assert link.complete_proposition_id == preview.direct_assessments[0].proposition.id
        (early_edge,) = first_delta.qualified_subject_edges
        (neighborhood,) = first_prefix.qualified_event_neighborhoods
        assert neighborhood.subject_edge_id == early_edge.id
        assert neighborhood.complete_proposition_id == link.complete_proposition_id
        assert neighborhood.status == "qualified_pending"
        assert neighborhood.epistemic_scope is link.assertion.epistemic_scope
        assert neighborhood.attribution_basis is link.assertion.attribution_basis
        assert neighborhood.literal_object.text == link.assertion.object_value
        assert neighborhood.predicate_expression.text == "announced"
        assert neighborhood.time is not None and neighborhood.time.text == "In June 2024"
        assert neighborhood.manner is None
        for span in (
            neighborhood.literal_object,
            neighborhood.predicate_expression,
            neighborhood.time,
        ):
            assert (
                link.support.exact_text[
                    span.start - link.support.start_char : span.end - link.support.start_char
                ]
                == span.text
            )
        assert neighborhood.source_context.location.start_char == link.support.start_char
        assert neighborhood.source_context.location.end_char == link.support.end_char
        assert neighborhood.source_context.exact_text == link.support.exact_text
        from kotekomi_application.ingestion_inspection_reader import (
            load_committed_paragraph_receipt_bindings,
        )

        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            ((checkpoint, validated),) = load_committed_paragraph_receipt_bindings(
                outcome.ingestion_run_id, ledger, archive
            )
            assert checkpoint.graph_delta_sha256 is not None
            fold = open_committed_graph_fold(outcome.ingestion_run_id, ledger, archive)
            with pytest.raises(ValueError, match="exact prepared receipt"):
                fold.apply(first_delta, checkpoint.graph_delta_sha256)
            prepared = fold.prepare(
                checkpoint, validated, source_id=link.support.source_id, ledger=ledger
            )
            assert prepared == first_delta
            assert not fold.snapshot().qualified_event_neighborhoods
            altered = prepared.model_copy(update={"qualified_subject_edges": ()})
            with pytest.raises(ValueError, match="exact prepared receipt"):
                fold.apply(
                    altered, sha256(canonical_committed_graph_delta_bytes(altered)).hexdigest()
                )
            assert not fold.snapshot().qualified_event_neighborhoods
            fold.apply(prepared, checkpoint.graph_delta_sha256)
            assert fold.snapshot() == first_prefix
            fold.apply(prepared, checkpoint.graph_delta_sha256)
            assert fold.snapshot() == first_prefix
        stable_edge_key = "\x1f".join(
            (
                early_edge.event_mention_id,
                early_edge.complete_proposition_id,
                early_edge.subject_mention_id,
            )
        )
        assert early_edge.id == "pge_" + sha256(stable_edge_key.encode()).hexdigest()[:24]
        assert early_edge.complete_proposition_id == link.complete_proposition_id
        assert early_edge.event_mention_id == link.event_mention.id
        assert early_edge.source_grounded_event_id == link.source_grounded_event_id
        assert early_edge.support_evidence_target_id == link.support.id
        assert early_edge.support_validation_attempt_id == link.support_validation_attempt_id
        assert early_edge.role_reference_decision_ids == link.role_reference_decision_ids
        assert early_edge.source_citation_reference_ids == link.source_citation_reference_ids
        assert (
            early_edge.subject_mention_id
            == link.subject_occurrence.hybrid_lineage["mention_candidate_id"]
        )
        assert early_edge.subject_provisional_entity_id in {
            row.provisional_entity_id for row in first_prefix.identities.mentions
        }

    else:
        assert not links
    if wrong_kind:
        assert not preview.direct_assessments
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            assert not any(
                item.proposed_json.get("record_type") == "Assertion"
                for item in ledger.list_proposed_changes()
            )
            assert not ledger.list_assertions()
        return
    (assessment,) = preview.direct_assessments
    assert not preview.governed_enrichment_requested and not preview.event_type_assignments
    assert assessment.bound.object.text == "Beacon, an AI service for local clinics"
    assert assessment.bound.time is not None and assessment.bound.time.text == "In June 2024"
    assert assessment.decision.disposition.value == ("supported" if supported else "held")
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        events = [
            item
            for item in ledger.list_proposed_changes()
            if item.proposed_json.get("record_type") == "Event"
        ]
        direct = [
            item
            for item in ledger.list_proposed_changes()
            if isinstance(lineage := item.proposed_json.get("hybrid_lineage"), dict)
            and "direct_event_complete_proposition_id" in lineage
        ]
        assert len(events) == 1 and events[0].review_status is ReviewStatus.PENDING
        assert not ledger.list_assertions()
        if not supported:
            assert not direct
            return
        # HP10 rewraps the independently qualified HP7 bodies; rehashing a
        # copied plan and its receipt cannot change or omit those facts.
        from kotekomi_application.hybrid_standing_facts import (
            _planned_change,  # pyright: ignore[reportPrivateUsage]
        )

        hp10 = next(item for item in receipt.stages if item.stage_id.value == "hp10_standing_facts")
        assert hp10.output_id is not None
        original_plan = load_standing_fact_plan(hp10.output_id, ledger, archive)
        (original_direct,) = (
            item
            for item in original_plan.proposed_changes
            if isinstance(lineage := item.proposed_json.get("hybrid_lineage"), dict)
            and "direct_event_complete_proposition_id" in lineage
        )
        manifest = load_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id, archive)
        (work,) = manifest.work_items
        for tamper in ("change", "qualifier", "omit", "duplicate"):
            body = json.loads(json.dumps(original_direct.proposed_json))
            if tamper == "qualifier":
                body["record"]["qualifiers"]["time"] = "In July 2024"
            else:
                body["record"]["relation_label"] = "misreported"
            forged_change = _planned_change(
                original_plan.provenance_activity_id,
                original_direct.source_id,
                original_direct.document_id,
                body,
            )
            changes = [
                item
                for item in original_plan.proposed_changes
                if tamper == "duplicate" or item.id != original_direct.id
            ]
            if tamper != "omit":
                changes.append(forged_change)
            payload = original_plan.model_dump(mode="json", exclude={"id"})
            payload["proposed_changes"] = [
                item.model_dump(mode="json") for item in sorted(changes, key=lambda item: item.id)
            ]
            forged_plan = StandingFactPlan.model_validate_json(
                json.dumps({"id": _content_id("sfp", payload), **payload})
            )
            forged_bytes = canonical_standing_fact_plan_bytes(forged_plan)
            forged_sha = sha256(forged_bytes).hexdigest()
            archive.put_standing_fact_plan(forged_plan, forged_bytes, forged_sha)
            forged_receipt = receipt.model_copy(
                update={
                    "stages": tuple(
                        item.model_copy(
                            update={"output_id": forged_plan.id, "output_sha256": forged_sha}
                        )
                        if item == hp10
                        else item
                        for item in receipt.stages
                    ),
                    "proposed_change_ids": tuple(sorted(item.id for item in changes)),
                }
            )
            with pytest.raises(
                ValueError, match="HP-10 (carried parent proposal|repeats one record identity)"
            ):
                validate_hybrid_paragraph_receipt(forged_receipt, manifest, work, ledger, archive)
        assert load_standing_fact_plan(original_plan.id, ledger, archive) == original_plan
        (proposal,) = direct
        claim = ProposedAssertion.model_validate_json(json.dumps(proposal.proposed_json["record"]))
        assert proposal.review_status is ReviewStatus.PENDING
        assert claim.relation_label == "announce"
        assert claim.object_value == "Beacon, an AI service for local clinics"
        assert claim.qualifiers["time"] == "In June 2024"
        assert claim.subject_entity_id is not None
        validator = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        validator(proposal)
        for field in ("source", "predicate", "object", "time", "trace", "preview"):
            body = json.loads(json.dumps(proposal.proposed_json))
            changed = proposal
            if field == "source":
                changed = proposal.model_copy(update={"source_id": "src_foreign"})
            elif field == "predicate":
                body["record"]["relation_label"] = "approve"
            elif field == "object":
                body["record"]["object_value"] = "Beacon"
            elif field == "time":
                body["record"]["qualifiers"]["time"] = "In July 2024"
            elif field == "trace":
                body["hybrid_lineage"]["linguistic_trace_id"] = "xst_" + "0" * 24
            else:
                body["identity_reconciliation"]["preview_id"] = "erp_" + "0" * 24
            if field != "source":
                changed = proposal.model_copy(update={"proposed_json": body})
            with pytest.raises(ValueError, match="direct Event Assertion differs"):
                validator(changed)
        assert not ledger.list_assertions()
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "ingestions",
                "paragraph",
                outcome.ingestion_run_id,
                "--node",
                receipt.paragraph_node_id,
                "--phase",
                stage.stage_id.value,
                "--format",
                "json",
            ]
        )
        == 0
    )
    assert assessment.proposition.id in capsys.readouterr().out

    # Normal direct assertions also reach the terminal Viewer as planned
    # proposals, without being accepted or reducing their source evidence.
    from kotekomi_adapters.extraction_view.render import profile_annotations
    from kotekomi_application.ingestion_inspection import build_profile
    from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

    (paragraph,) = load_paragraph_inputs(
        state / "kotekomi.db", state / "archive", ingestion_run_id=outcome.ingestion_run_id
    )
    profile = build_profile(
        text=paragraph.text,
        representation_id=paragraph.representation_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        node_start_char=paragraph.node_start_char,
        stage_outputs=paragraph.stage_outputs,
        bundle=paragraph.bundle,
    )
    changes = [c for p in profile.proposal_plan for c in p.proposed_changes]
    assert {"Actor", "Event", "Assertion"} <= {c.record_type for c in changes} or {
        "Organization",
        "Event",
        "Assertion",
    } <= {c.record_type for c in changes}
    (planned,) = [c for c in changes if c.record_type == "Assertion"]
    assert planned.assertion is not None
    assert planned.assertion.object_value == claim.object_value
    assert planned.assertion.relation_label == claim.relation_label
    assert planned.assertion.evidence_target_ids == claim.evidence_target_ids
    assert planned.evidence_spans and "Mira announced Beacon" in planned.evidence_spans[0].text
    (witness,) = [r for r in profile.records if r.data.get("planned_assertions")]
    assert witness.data["disposition"] == "proposed"
    assert planned.evidence_spans[0] in witness.spans
    annotations = {a.key: a for a in profile_annotations(profile)}
    assert "awaiting review" in annotations[witness.key].details
    assert planned.evidence_spans[0] in annotations[witness.key].related_spans

    # The new read projection does not manufacture immutable review authority.
    # Reuse the ordinary captured Ledger for independent disposable review paths.
    from datetime import UTC, datetime
    from shutil import copy2

    from kotekomi_application.proposed_change_review import (
        ReviewProposedChangeInput,
        approve_proposed_change,
        edit_proposed_change,
        reject_proposed_change,
    )
    from kotekomi_domain import Actor

    (link,) = links  # Earlier adverse cases have returned.
    now = datetime.now(UTC)
    original_db = state / "kotekomi.db"
    approved_db = tmp_path / "qualified-approved.db"
    copy2(original_db, approved_db)
    with sqlite_ledger_transaction(approved_db, create=False) as ledger:
        validator = validate_event_proposal_acceptance(approved_db, state / "archive", ledger)
        for record_id in (link.event_proposal_id, link.subject_proposal_id):
            approve_proposed_change(
                ReviewProposedChangeInput(record_id, "fixture", now, validate_acceptance=validator),
                ledger,
            )
        (still_pending,) = project_qualified_event_subject_links(
            document_plan.stem, ledger, archive
        )
        assert still_pending.status.value == "pending"
        approve_proposed_change(
            ReviewProposedChangeInput(
                link.assertion_proposal_id,
                "fixture",
                now,
                canonical_predicate=link.assertion.relation_label,
                validate_acceptance=validator,
            ),
            ledger,
        )
        (accepted,) = project_qualified_event_subject_links(document_plan.stem, ledger, archive)
        assert accepted.status.value == "accepted"
        assert accepted.event_id == link.event_id and accepted.assertion == link.assertion
        assert accepted.subject_identity == link.subject_identity
        actual_claim = ledger.get_assertion(claim.id)
        assert actual_claim is not None
        # Pin an actual reviewed Event and Assertion, not a constructed graph.
        from kotekomi_application.accepted_graph_base import (
            build_accepted_graph_base,
            load_accepted_graph_base,
            pin_accepted_graph_base,
        )

        digest = pin_accepted_graph_base(ledger, archive)
        base = load_accepted_graph_base(digest, archive)
        assert base == build_accepted_graph_base(ledger)
        assert actual_claim in base.records
        assert ledger.get_event(link.event_id) in base.records
        assert {row.evidence_target_id for row in base.assertion_evidence_links} == set(
            actual_claim.evidence_target_ids
        )
        assert len(base.validation_attempts) == len(base.assertion_evidence_links)
        assert {row.id for row in base.evidence_targets}.issuperset(
            actual_claim.evidence_target_ids
        )
        assert all(
            ledger.get_provenance_activity(row.id) == row for row in base.provenance_activities
        )
        actual_links = ledger.list_assertion_evidence_links()
        (actual_link,) = actual_links
        unrelated_activity = next(
            activity
            for activity in ledger.list_provenance_activities()
            if activity.activity_type == "proposed_change_approved"
            and activity.id != actual_link.provenance_id
            and actual_claim.id not in activity.output_ids
        )
        with monkeypatch.context() as tamper:
            tamper.setattr(
                ledger,
                "list_assertion_evidence_links",
                lambda: (actual_link.model_copy(update={"provenance_id": unrelated_activity.id}),),
            )
            with pytest.raises(ValueError, match="review provenance"):
                build_accepted_graph_base(ledger)
        from kotekomi_domain import AssertionStatus

        # A standalone stored proposal has no accepted authority; a linked
        # proposed Assertion cannot be made into a dangling accepted edge.
        stored_proposed = actual_claim.model_copy(
            update={"id": "ast_unreviewed_control", "status": AssertionStatus.PROPOSED}
        )
        ledger.save_assertion(stored_proposed)
        assert all(row.id != stored_proposed.id for row in ledger.list_accepted_graph_records())
        assert build_accepted_graph_base(ledger) == base
        ledger.save_assertion(actual_claim.model_copy(update={"status": AssertionStatus.PROPOSED}))
        try:
            with pytest.raises(ValueError, match="dangling graph reference"):
                build_accepted_graph_base(ledger)
        finally:
            ledger.save_assertion(actual_claim)
        # Historical accepted statuses retain the exact recorded graph and
        # links. This is a disposable persisted-status control, not a new review.
        for historical_status in (AssertionStatus.SUPERSEDED, AssertionStatus.RETRACTED):
            historical_claim = actual_claim.model_copy(update={"status": historical_status})
            ledger.save_assertion(historical_claim)
            historical_base = build_accepted_graph_base(ledger)
            assert historical_claim in historical_base.records
            assert historical_base.assertion_evidence_links == base.assertion_evidence_links
        ledger.save_assertion(actual_claim)
        actual_records = ledger.list_accepted_graph_records()
        source = ledger.get_source(actual_claim.source_ids[0])
        assert source is not None
        real_source = ledger.get_source
        foreign_source = source.model_copy(update={"id": "src_foreign_assertion_control"})

        def foreign_source_lookup(source_id: str):
            return foreign_source if source_id == foreign_source.id else real_source(source_id)

        with monkeypatch.context() as tamper:
            tamper.setattr(ledger, "get_source", foreign_source_lookup)
            tamper.setattr(
                ledger,
                "list_accepted_graph_records",
                lambda: tuple(
                    row.model_copy(update={"source_ids": (foreign_source.id,)})
                    if row.id == actual_claim.id
                    else row
                    for row in actual_records
                ),
            )
            with pytest.raises(ValueError, match="must belong to the accepted Assertion"):
                build_accepted_graph_base(ledger)
        assert pin_accepted_graph_base(ledger, archive) == digest
        with monkeypatch.context() as tamper:
            tamper.setattr(ledger, "list_accepted_graph_records", lambda: (actual_claim,))
            with pytest.raises(ValueError, match="dangling graph reference"):
                build_accepted_graph_base(ledger)
        edited_body = actual_claim.model_dump(mode="json")
        edited_body.pop("provenance_activity_ids")
        event_record = ledger.get_event(link.event_id)
        assert event_record is not None
        assert (
            not event_record.participant_actor_ids and not event_record.participant_organization_ids
        )
        ledger.save_event(event_record.model_copy(update={"name": "source-proof no longer exact"}))
        (stale,) = project_qualified_event_subject_links(document_plan.stem, ledger, archive)
        assert stale.status.value == "held"
        assert stale.held_reason == "accepted_record_missing_or_changed"

    rejected_db = tmp_path / "qualified-rejected.db"
    copy2(original_db, rejected_db)
    with sqlite_ledger_transaction(rejected_db, create=False) as ledger:
        reject_proposed_change(
            ReviewProposedChangeInput(link.event_proposal_id, "fixture", now, reason="wrong Event"),
            ledger,
        )
        (rejected,) = project_qualified_event_subject_links(document_plan.stem, ledger, archive)
        assert rejected.status.value == "held"
        assert rejected.event_review_status is ReviewStatus.REJECTED
        assert not ledger.list_assertions()
        assert (
            read_committed_graph_prefix(outcome.ingestion_run_id, ledger, archive) == first_prefix
        )

    edited_db = tmp_path / "qualified-edited.db"
    copy2(original_db, edited_db)
    with sqlite_ledger_transaction(edited_db, create=False) as ledger:
        validator = validate_event_proposal_acceptance(edited_db, state / "archive", ledger)
        other = Actor(id="act_" + "a" * 24, name="Other established person")
        ledger.save_actor(other)
        for record_id in (link.event_proposal_id, link.subject_proposal_id):
            approve_proposed_change(
                ReviewProposedChangeInput(record_id, "fixture", now, validate_acceptance=validator),
                ledger,
            )
        edited_body["subject_entity_id"] = other.id
        edit_proposed_change(
            ReviewProposedChangeInput(
                link.assertion_proposal_id,
                "fixture",
                now,
                canonical_predicate=link.assertion.relation_label,
                accepted_record_json=edited_body,
                validate_acceptance=validator,
            ),
            ledger,
        )
        (edited,) = project_qualified_event_subject_links(document_plan.stem, ledger, archive)
        assert edited.status.value == "held"
        assert edited.assertion_review_status is ReviewStatus.EDITED
        assert edited.assertion.subject_entity_id == link.assertion.subject_entity_id
        edited_claim = ledger.get_assertion(claim.id)
        assert edited_claim is not None and edited_claim.subject_entity_id == other.id
        assert (
            read_committed_graph_prefix(outcome.ingestion_run_id, ledger, archive) == first_prefix
        )

    # The plan's immutable source identity cannot be replaced with an extant foreign row.
    with sqlite_ledger_transaction(original_db, create=False) as ledger:
        original_lookup = ledger.get_proposed_change
        committed = original_lookup(link.assertion_proposal_id)
        assert committed is not None
        changed = committed.model_copy(update={"source_id": "src_foreign"})

        def foreign_lookup(record_id: str) -> ProposedChange | None:
            return changed if record_id == changed.id else original_lookup(record_id)

        with monkeypatch.context() as patch:
            patch.setattr(ledger, "get_proposed_change", foreign_lookup)
            with pytest.raises(ValueError, match="committed Plan proposal"):
                project_qualified_event_subject_links(document_plan.stem, ledger, archive)
        assert not ledger.list_assertions()
        assert project_qualified_event_subject_links(document_plan.stem, ledger, archive) == links


@pytest.mark.parametrize(
    "verdict",
    (
        "supported",
        "unsupported",
        "unclear",
        "scheduled",
        "late_supported",
        "late_unclear",
        "late_competing",
        "late_future",
        "late_budget",
        "late_future_competitor",
        "late_unclear_plain",
        "late_reviewed_replay",
    ),
)
def test_named_source_context_reaches_ordinary_hp2_from_committed_earlier_role(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    verdict: str,
) -> None:
    import hashlib
    from datetime import UTC, datetime

    from kotekomi_application.committed_graph_delta import (
        canonical_committed_graph_delta_bytes,
        open_committed_graph_fold,
        read_committed_graph_prefix,
    )
    from kotekomi_application.hybrid_document_orchestration import (
        HybridStageId,
        IngestionParagraphCheckpoint,
        load_hybrid_pipeline_policy_manifest,
        read_hybrid_stage_output,
        verify_named_source_decisions,
    )
    from kotekomi_application.hybrid_document_references import (
        HybridReferencePreview,
        NamedSourceContextPacket,
        build_hybrid_reference_preview_record,
    )
    from kotekomi_application.identity_occurrence_acceptance import (
        IdentityOccurrenceProposalInput,
        accept_identity_occurrence,
        ingested_grounding_candidates,
        propose_reviewed_identity_occurrence,
    )
    from kotekomi_application.ingestion_inspection import HybridParagraphProgress
    from kotekomi_application.ingestion_inspection_reader import load_committed_paragraph_receipts
    from kotekomi_application.local_identity_projection import (
        project_local_identities,
        project_working_graph,
    )
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_domain import IdentityOccurrenceKind, ModelRun
    from kotekomi_pipelines.ingestion_workflow import ingest_user_file

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    first = "Northstar director Mira Linden announced a plan."
    later = "Linden announced a plan."
    competing = "Northstar director Leona Linden announced a plan."
    alternate_prior = "Northstar director Nadia Holt announced a plan."
    later_clauses = (
        "HOLT announced a plan.",
        *(
            f"Linden announced a {value}."
            for value in ("plan", "draft", "report", "policy", "schedule", "proposal")
        ),
    )
    scheduled = verdict == "scheduled"
    budget = verdict == "late_budget"
    reviewed_replay = verdict == "late_reviewed_replay"
    late = verdict.startswith("late_")
    paragraphs = (
        (first, " ".join((alternate_prior, *later_clauses[1:5], "Holt announced a plan.")))
        if budget
        else (" ".join((first, competing, later)),)
        if verdict == "late_competing"
        else (" ".join((later, first)),)
        if verdict == "late_future"
        else (" ".join((first, later, competing)),)
        if verdict == "late_future_competitor"
        else (" ".join((first, later, "Beacon announced a plan.")),)
        if reviewed_replay
        else (" ".join((first, later)),)
        if late
        else (first, alternate_prior, " ".join(later_clauses), competing, later)
        if scheduled
        else (first, later, competing, later)
    )
    names_by_segment: dict[str, tuple[str, ...]] = {
        first: ("Northstar", "Mira Linden"),
        competing: ("Northstar", "Leona Linden"),
        alternate_prior: ("Northstar", "Nadia Holt"),
        **{clause: (clause.split()[0],) for clause in later_clauses},
    }
    if budget:
        later_clauses += ("Holt announced a plan.",)
        names_by_segment["Holt announced a plan."] = ("Holt",)
    if reviewed_replay:
        later_clauses += ("Beacon announced a plan.",)
        names_by_segment["Beacon announced a plan."] = ("Beacon",)
    if late and verdict != "late_unclear_plain":
        names_by_segment[first] = (*names_by_segment[first], "Northstar director Mira Linden")
    names = tuple(dict.fromkeys(name for values in names_by_segment.values() for name in values))

    class NamedAnalyzer(ChosenAnalyzer):
        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            if request.source_text.rstrip() in (first, competing, alternate_prior):
                given, surname = names_by_segment[request.source_text.rstrip()][1].split()
                rows = [
                    ("Northstar", "PROPN", "compound", 2),
                    ("director", "NOUN", "nmod:desc", 4),
                    (given, "PROPN", "flat", 4),
                    (surname, "PROPN", "nsubj", 5),
                    ("announced", "VERB", "root", 0),
                    ("a", "DET", "det", 7),
                    ("plan", "NOUN", "obj", 5),
                    (".", "PUNCT", "punct", 5),
                ]
            elif request.source_text.rstrip() in later_clauses:
                surname, _, _, noun = request.source_text.strip().rstrip(".").split()
                rows = [
                    (surname, "PROPN", "nsubj", 2),
                    ("announced", "VERB", "root", 0),
                    ("a", "DET", "det", 4),
                    (noun, "NOUN", "obj", 2),
                    (".", "PUNCT", "punct", 2),
                ]
            else:
                return super().analyze(request)
            return dependency_analysis(request.source_text, rows, "announce")

    install_ingestion_fixtures(
        monkeypatch,
        analyzer=NamedAnalyzer(),
        event_verb="announced",
        subjects=names,
    )

    def parser(_: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser("\n\n".join(paragraphs), paragraphs)

    def propose(_: _FixtureMentionProposer, request: MentionProposalInput) -> MentionProposalBatch:
        proposals: list[MentionProposal] = []
        for segment in request.source_segments:
            for name in names_by_segment.get(segment.exact_text.rstrip(), ()):
                start = segment.exact_text.index(name)
                proposals.append(
                    MentionProposal(
                        segment.label,
                        name,
                        start,
                        start + len(name),
                        ("organization" if name == "Northstar" else "person",),
                        0.99,
                    )
                )
        return _FixtureMentionProposer.batch(tuple(proposals))

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
    previous = FixtureModelTaskRuntime.run_model_task
    named_calls: list[ModelTaskRequest] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3":
            for name in names:
                if f"candidate_text: {name}\n".encode() in task.rendered_input:
                    kind = "organization" if name in ("Northstar", "Beacon") else "person"
                    return replace(
                        reply,
                        raw_output=(
                            "referentiality: specific_entity\n"
                            f"contextual_kind: {kind}\n"
                            "discourse_role: participant\nsupport: s1\n"
                        ).encode(),
                    )
        if task.task_type == "hybrid_mention_boundary_adjudication" and late:
            labels = [
                line.split(" |")[0]
                for line in task.rendered_input.decode().splitlines()
                if line.startswith("c") and line.endswith(" |")
            ]
            return replace(
                reply, raw_output="\n".join(f"{label} | complete" for label in labels).encode()
            )
        if task.task_type == "named_source_context_validation":
            named_calls.append(task)
            named_verdict = (
                "supported"
                if scheduled
                or budget
                or verdict in ("late_future_competitor", "late_reviewed_replay")
                else "unclear"
                if verdict == "late_unclear_plain"
                else verdict.removeprefix("late_")
            )
            return replace(
                reply,
                raw_output=(
                    f"verdict: {named_verdict}\nreason: Fixture bounded source judgment."
                ).encode(),
            )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        if task.task_type == "hybrid_standing_fact_qualification":
            return replace(
                reply, raw_output=b"outcome: supported_standing_fact\nreason: Fixture source."
            )
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        if "announced" not in window:
            return ()
        index = window.index("announced")
        return (
            (
                PredicateRoleInterval(label="ARG0", start=0, end=index),
                PredicateRoleInterval(label="PRED", start=index, end=index + 1),
                PredicateRoleInterval(label="ARG1", start=index + 1, end=len(window) - 1),
            ),
        )

    config = install_predicate_argument_fixture(monkeypatch, tmp_path, frames).config_on()
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")

    from kotekomi_application.document_proposal_replay import exact_document_proposal_key
    from kotekomi_application.ingestion_runs import (
        IngestionRunClock,
        IngestionRunIdFactory,
        IngestionRunRepository,
        StartIngestionRunInput,
        start_ingestion_run,
    )
    from kotekomi_application.proposed_change_review import (
        ReviewProposedChangeInput,
        approve_proposed_change,
        edit_proposed_change,
        reject_proposed_change,
    )
    from kotekomi_domain import IngestionRun

    prior_changes: tuple[ProposedChange, ...] = ()
    runs: list[list[HybridParagraphProgress]] = []
    for attempt in range(2 if reviewed_replay or not late else 1):
        progress: list[HybridParagraphProgress] = []
        err = StringIO()

        # Old HP9 admission with identical Work/graph stages, then current closure policy.
        def old_start(
            input: StartIngestionRunInput,
            repository: IngestionRunRepository,
            id_factory: IngestionRunIdFactory,
            clock: IngestionRunClock,
        ) -> IngestionRun:
            return start_ingestion_run(
                replace(input, document_reconciliation_policy_id=None),
                repository,
                id_factory,
                clock,
            )

        with monkeypatch.context() as policy_patch:
            if reviewed_replay and attempt == 0:
                policy_patch.setattr(ingestion_workflow, "start_ingestion_run", old_start)
            assert (
                ingest_user_file(
                    config_path=config,
                    source_file_path=PDF_FIXTURE,
                    source_url="https://example.test/named-source-context",
                    named_source_context_requested=True,
                    paragraph_progress=progress.append,
                    stdout=StringIO(),
                    stderr=err,
                )
                == 0
            ), err.getvalue()
            assert len(progress) == len(paragraphs)
            runs.append(progress)
        if reviewed_replay and attempt == 0:
            with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
                changes = ledger.list_proposed_changes()
                orgs = [p for p in changes if p.proposed_json.get("record_type") == "Organization"]
                assert len(orgs) == 2
                approve_proposed_change(
                    ReviewProposedChangeInput(orgs[0].id, "fixture-review", datetime.now(UTC)),
                    ledger,
                )
                record = orgs[1].proposed_json["record"]
                assert isinstance(record, dict)
                edit_proposed_change(
                    ReviewProposedChangeInput(
                        orgs[1].id,
                        "fixture-review",
                        datetime.now(UTC),
                        accepted_record_json={**record, "name": "Reviewed fixture organization"},
                    ),
                    ledger,
                )
                events = [p for p in changes if p.proposed_json.get("record_type") == "Event"]
                assert len(events) >= 2
                reject_proposed_change(
                    ReviewProposedChangeInput(events[0].id, "fixture-review", datetime.now(UTC)),
                    ledger,
                )
                prior_changes = ledger.list_proposed_changes()

    if late:
        progress = runs[-1]
        if reviewed_replay:
            before, current_run = runs
            assert [p.receipt.id for p in before] == [p.receipt.id for p in current_run]
            assert [p.checkpoint.receipt_sha256 for p in before] == [
                p.checkpoint.receipt_sha256 for p in current_run
            ]
            assert all(p.receipt_reused for p in current_run)
        expected = (
            4
            if budget
            else 2
            if reviewed_replay
            else int(
                verdict
                in (
                    "late_supported",
                    "late_unclear",
                    "late_future_competitor",
                    "late_unclear_plain",
                )
            )
        )
        assert len(named_calls) == expected, (
            "Only a new exact earlier qualified role may dispatch the late named judgment."
        )
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            run_id = progress[0].checkpoint.ingestion_run_id
            graph = read_committed_graph_prefix(run_id, ledger, archive)
            completed = load_committed_paragraph_receipts(run_id, ledger, archive)
            if budget:
                hp2 = completed[1].stage_outputs[HybridStageId.HP2_REFERENCES]
                assert isinstance(hp2, HybridReferencePreview)
                assert len(hp2.named_source_decisions) == 4
                assert graph.deltas[1].late_named_identity is not None
                (evidence,) = graph.deltas[1].late_named_identity
                assert evidence.packet.late_scope is not None
                assert evidence.packet.late_scope.remaining_judgments == 0
                assert not evidence.decisions and not evidence.traces
                (target,) = evidence.packet.targets
                assert target.span.text == "Holt"
                assert evidence.overflow_mention_ids == (target.mention_id,)
                run = ledger.get_ingestion_run(run_id)
                assert run is not None and run.ingestion_change_set_id is not None
                change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
                assert change_set is not None
                actors = [
                    Actor.model_validate_json(json.dumps(p.proposed_json["record"]))
                    for p in ledger.list_proposed_changes()
                    if p.id in change_set.proposed_change_ids
                    and p.proposed_json.get("record_type") == "Actor"
                ]
                assert {actor.name for actor in actors if "Holt" in actor.name} == {
                    "Nadia Holt",
                    "Holt",
                }
                assert not ledger.list_assertions()
                return
            hp2 = completed[0].stage_outputs[HybridStageId.HP2_REFERENCES]
            assert isinstance(hp2, HybridReferencePreview) and not hp2.named_source_decisions
            delta = graph.deltas[0]
            assert delta.schema_version == "committed_graph_delta_v4"
            assert delta.late_named_identity is not None
            if verdict == "late_future":
                assert delta.late_named_identity == ()
            else:
                (evidence,) = delta.late_named_identity
                assert evidence.packet.late_scope is not None
                assert evidence.packet.late_scope.remaining_judgments == 4
                if verdict in (
                    "late_supported",
                    "late_unclear",
                    "late_future_competitor",
                    "late_unclear_plain",
                    "late_reviewed_replay",
                ):
                    (judgment,) = evidence.decisions
                    assert len(evidence.traces) == 1
                    marked = json.loads(
                        named_calls[-1].rendered_input.rsplit(b"\n\n[task]\n", 1)[1]
                    )
                    assert marked["target_reference"] == "Linden"
                    assert marked["source_context_before_target"] == ""
                    assert marked["source_context_after_target"].strip() == "announced a plan."
                    assert judgment.target_mention_id == evidence.packet.targets[0].mention_id
                    assert marked["prior_exact_source_segment"].strip() == first
                    if verdict == "late_future_competitor":
                        assert b"Leona Linden" not in named_calls[0].rendered_input
                    assert marked["late_source_scope_sha256"]
                    # Real cold replay rejects rehashed missing/changed evidence, including unclear.
                    scope = evidence.packet.late_scope
                    forged_packet = evidence.packet.model_copy(
                        update={
                            "late_scope": scope.model_copy(
                                update={"pre_identity_sha256": "a" * 64}
                            ),
                        }
                    )
                    checkpoint = ledger.list_ingestion_paragraph_checkpoints(run_id)[0]
                    for forged in (
                        delta.model_copy(
                            update={
                                "late_named_identity": (evidence.model_copy(update={"traces": ()}),)
                            }
                        ),
                        delta.model_copy(
                            update={
                                "late_named_identity": (
                                    evidence.model_copy(update={"packet": forged_packet}),
                                )
                            }
                        ),
                        delta.model_copy(update={"late_named_identity": ()}),
                        delta.model_copy(
                            update={
                                "schema_version": "committed_graph_delta_v3",
                                "late_named_identity": None,
                            }
                        ),
                    ):
                        payload = canonical_committed_graph_delta_bytes(forged)
                        digest = hashlib.sha256(payload).hexdigest()

                        def forged_checkpoints(
                            _run: str, digest: str = digest
                        ) -> tuple[IngestionParagraphCheckpoint, ...]:
                            return (replace(checkpoint, graph_delta_sha256=digest),)

                        def forged_delta(_digest: str, payload: bytes = payload) -> bytes:
                            return payload

                        with monkeypatch.context() as custody:
                            custody.setattr(
                                ledger, "list_ingestion_paragraph_checkpoints", forged_checkpoints
                            )
                            custody.setattr(archive, "read_committed_graph_delta", forged_delta)
                            with pytest.raises(
                                ValueError,
                                match=(
                                    "exact named source judgment coverage|"
                                    "exact prepared late named identity packet|"
                                    "pinned late named identity policy"
                                ),
                            ):
                                read_committed_graph_prefix(run_id, ledger, archive)
                    assert read_committed_graph_prefix(run_id, ledger, archive) == graph
                    assert len(named_calls) == expected
                else:
                    assert not evidence.decisions and not evidence.traces
                    assert evidence.packet.targets[0].status == "ambiguous"

            target = next(
                m for m in graph.identities.mentions if m.occurrence.observed_name == "Linden"
            )
            earlier = next(
                m for m in graph.identities.mentions if m.occurrence.observed_name == "Mira Linden"
            )
            assert (target.current_entity_id == earlier.current_entity_id) == (
                verdict in ("late_supported", "late_future_competitor", "late_reviewed_replay")
            )
            assert target.mention_id != earlier.mention_id
            if verdict in (
                "late_supported",
                "late_unclear",
                "late_future_competitor",
                "late_unclear_plain",
                "late_reviewed_replay",
            ):
                run = ledger.get_ingestion_run(run_id)
                assert run is not None and run.ingestion_change_set_id is not None
                change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
                assert change_set is not None
                current = [
                    p
                    for p in ledger.list_proposed_changes()
                    if p.id in change_set.proposed_change_ids
                ]
                actors = [
                    Actor.model_validate_json(json.dumps(p.proposed_json["record"]))
                    for p in current
                    if p.proposed_json.get("record_type") == "Actor"
                ]
                matching = [
                    actor
                    for actor in actors
                    if "Linden" in actor.name and "Leona" not in actor.name
                ]
                expect_supported = verdict not in ("late_unclear", "late_unclear_plain")
                assert len(matching) == (1 if expect_supported else 2), (
                    "HP9 must carry exact current graph identity."
                )
                canonical = next(actor for actor in matching if actor.name == "Mira Linden")
                claims = [
                    ProposedAssertion.model_validate_json(json.dumps(p.proposed_json["record"]))
                    for p in current
                    if p.proposed_json.get("record_type") == "Assertion"
                ]
                assert any(claim.subject_entity_id == canonical.id for claim in claims)
                from kotekomi_application.committed_graph_delta import (
                    read_graph_identity_reconciliation_authority,
                )
                from kotekomi_application.document_entity_reconciliation import (
                    build_document_entity_reconciliation_preview,
                    canonical_document_entity_reconciliation_preview_bytes,
                    load_document_entity_reconciliation_preview,
                    load_reconciled_document_proposal_plan,
                    read_document_plan_from_parents,
                )
                from kotekomi_application.ingestion_inspection_reader import (
                    load_committed_paragraph_receipt_bindings,
                )

                bindings = load_committed_paragraph_receipt_bindings(run_id, ledger, archive)
                authority = read_graph_identity_reconciliation_authority(
                    run_id, ledger, archive, bindings=bindings, prefix=graph
                )
                assert authority is not None and run.representation_id is not None
                parents = tuple(
                    plan
                    for v in completed
                    if isinstance(
                        plan := v.stage_outputs.get(HybridStageId.HP10_STANDING_FACTS),
                        StandingFactPlan,
                    )
                )
                retained = read_document_plan_from_parents(
                    parents,
                    representation_id=run.representation_id,
                    proposed_change_ids=change_set.proposed_change_ids,
                    ledger=ledger,
                    archive=archive,
                    graph_authority=authority,
                )
                assert retained is not None
                preview = retained.preview
                assert preview.schema_version == "document_entity_reconciliation_preview_v3"
                assert preview.graph_identity_proof == authority.proof
                assert (
                    load_document_entity_reconciliation_preview(
                        preview.id, ledger=ledger, archive=archive
                    )
                    == preview
                )
                assert (
                    load_reconciled_document_proposal_plan(
                        retained.plan.id, ledger=ledger, archive=archive
                    )
                    == retained.plan
                )
                source_claims = tuple(
                    p
                    for p in current
                    if p.proposed_json.get("record_type") == "Assertion"
                    and p.review_status is ReviewStatus.PENDING
                )
                assert source_claims
                validate_assertion_publications(source_claims, ledger, archive)
                if verdict == "late_supported":
                    from kotekomi_application.graph_patch_review import read_verified_review_source
                    from kotekomi_application.ingestion_observability import (
                        InspectIngestionInput,
                        inspect_ingestion,
                    )

                    verified = read_verified_review_source(run_id, ledger, archive)
                    assert verified.retained.plan == retained.plan
                    verified.verify_retained_pins()
                    inspection = inspect_ingestion(InspectIngestionInput(run_id), ledger, archive)
                    assert inspection is not None
                    old_preview = build_document_entity_reconciliation_preview(
                        parents, ledger, representation_id=run.representation_id
                    )
                    old_anchor = next(
                        c
                        for c in old_preview.clusters
                        if c.preferred_name == "Northstar director Mira Linden"
                    )
                    # Exact current accepted-record collision guard; no real accepted writes here.
                    blocked = replace(
                        authority, accepted_record_ids=frozenset({old_anchor.record_id})
                    )
                    assert (
                        build_document_entity_reconciliation_preview(
                            parents,
                            ledger,
                            representation_id=run.representation_id,
                            graph_authority=blocked,
                        )
                        == old_preview
                    )
                working = project_working_graph(run_id, ledger, archive)
                if expect_supported:
                    relevant = {
                        m.mention_id
                        for m in graph.identities.mentions
                        if m.occurrence.observed_name
                        in ("Northstar director Mira Linden", "Mira Linden", "Linden")
                    }
                    assert {
                        m.decision.reconciled_record_id
                        for m in working.identities.legacy_candidate_mappings
                        if m.mention_id in relevant
                    } == {canonical.id}
                # Rehash the preview itself; retain real parent proofs and alter only graph custody.
                proof_changes: list[dict[str, JsonValue]] = [
                    {"delta_sha256s": ["a" * 64, *graph.delta_sha256s[1:]]}
                ]
                if reviewed_replay:
                    proof_changes.append(
                        {"ingestion_run_id": runs[0][0].checkpoint.ingestion_run_id}
                    )
                for foreign in proof_changes:
                    payload = json.loads(
                        canonical_document_entity_reconciliation_preview_bytes(preview)
                    )
                    payload["graph_identity_proof"].update(foreign)
                    payload.pop("id")
                    forged_id = (
                        "erp_"
                        + hashlib.sha256(
                            json.dumps(
                                payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                            ).encode()
                        ).hexdigest()[:24]
                    )
                    payload["id"] = forged_id
                    forged_bytes = (
                        json.dumps(
                            payload, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                        )
                        + "\n"
                    ).encode()

                    def read_forged(_id: str, body: bytes = forged_bytes) -> bytes:
                        return body

                    with monkeypatch.context() as custody:
                        custody.setattr(
                            archive, "read_document_entity_reconciliation_preview", read_forged
                        )
                        with pytest.raises(
                            ValueError,
                            match="graph identity proof differs from exact committed source prefix",
                        ):
                            load_document_entity_reconciliation_preview(
                                forged_id, ledger=ledger, archive=archive
                            )
                if reviewed_replay:
                    with pytest.raises(
                        ValueError,
                        match=(
                            "IngestionChangeSet does not match|reconciliation evidence is missing"
                        ),
                    ):
                        read_document_plan_from_parents(
                            parents,
                            representation_id=run.representation_id,
                            proposed_change_ids=change_set.proposed_change_ids,
                            ledger=ledger,
                            archive=archive,
                        )

                    by_key = {exact_document_proposal_key(p): p for p in current}
                    for old in prior_changes:
                        if old.proposed_json.get("record_type") not in ("Event", "Organization"):
                            continue
                        current_equivalent = by_key.get(exact_document_proposal_key(old))
                        assert current_equivalent is not None
                        stored = ledger.get_proposed_change(old.id)
                        if old.review_status is ReviewStatus.PENDING:
                            assert (
                                stored is not None
                                and stored.review_status is ReviewStatus.SUPERSEDED
                            )
                            assert current_equivalent.review_status is ReviewStatus.PENDING
                        else:
                            assert (
                                stored == old
                                and current_equivalent.review_status is ReviewStatus.SUPERSEDED
                            )
            assert not ledger.list_assertions()
        return
    before, retry = runs
    if scheduled:
        assert all(item.receipt_reused for item in retry)
        assert len(named_calls) == 4, (
            "Only first four individually eligible source targets must dispatch."
        )
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            first_graph = read_committed_graph_prefix(
                before[0].checkpoint.ingestion_run_id, ledger, archive
            )
            completed = load_committed_paragraph_receipts(
                before[0].checkpoint.ingestion_run_id, ledger, archive
            )
            hp2 = completed[2].stage_outputs[HybridStageId.HP2_REFERENCES]
            assert isinstance(hp2, HybridReferencePreview) and hp2.named_source_context is not None
            eligible = sorted(
                (t for t in hp2.named_source_context.targets if t.span.text == "Linden"),
                key=lambda t: t.span.start_char,
            )
            assert len(eligible) == 6
            excluded = next(t for t in hp2.named_source_context.targets if t.span.text == "HOLT")
            assert any(ref.candidate_id == excluded.mention_id for ref in hp2.reference_decisions)
            assert [d.target_mention_id for d in hp2.named_source_decisions] == [
                t.mention_id for t in eligible[:4]
            ]
            assert excluded.status == "unique_role_candidate"
            assert hp2.named_source_overflow_mention_ids == tuple(
                t.mention_id for t in eligible[4:]
            )
            assert all(t.candidate_count == 1 and t.candidate_digest for t in eligible)
            marked = [
                json.loads(call.rendered_input.rsplit(b"\n\n[task]\n", 1)[1])
                for call in named_calls
            ]
            assert [item["target_mention_id"] for item in marked] == [
                t.mention_id for t in eligible[:4]
            ]
            assert all(
                item["source_context_before_target"] == "" and item["target_reference"] == "Linden"
                for item in marked
            )
            assert [item["source_context_after_target"].strip() for item in marked] == [
                "announced a plan.",
                "announced a draft.",
                "announced a report.",
                "announced a policy.",
            ]
            assert len({item["source_segment_ordinal"] for item in marked}) == 4
            # Coverage includes the explicit overflow from the same shared scheduler.
            receipt = completed[2]
            manifest = load_hybrid_pipeline_policy_manifest(
                receipt.receipt.policy_manifest_id, archive
            )
            values = hp2.model_dump(mode="json", exclude={"id"})
            values.pop("named_source_overflow_mention_ids")
            forged = build_hybrid_reference_preview_record(**values)
            with pytest.raises(ValueError, match="exact named source judgment coverage"):
                verify_named_source_decisions(forged, manifest, receipt.bundle, ledger, archive)
            final_hp2 = completed[4].stage_outputs[HybridStageId.HP2_REFERENCES]
            assert isinstance(final_hp2, HybridReferencePreview)
            assert final_hp2.named_source_context is not None
            assert not final_hp2.named_source_decisions
            assert (
                len(
                    [
                        r
                        for r in first_graph.identities.redirects
                        if r.basis == "contextual_named_reference"
                    ]
                )
                == 4
            )
            assert not ledger.list_assertions()
        return
    assert all(item.receipt_reused for item in retry)
    assert len(named_calls) == 1
    assert before[0].receipt.context_packet is None and before[2].receipt.context_packet is None
    assert (
        before[1].receipt.context_packet is not None
        and before[3].receipt.context_packet is not None
    )
    assert [item.receipt.id for item in before] == [item.receipt.id for item in retry]
    packets: list[NamedSourceContextPacket | None] = []
    previews: list[HybridReferencePreview] = []
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        for item in before:
            stage = item.receipt.stages[1]
            assert stage.output_id is not None
            _, output = read_hybrid_stage_output(
                HybridStageId.HP2_REFERENCES, stage.output_id, archive
            )
            assert isinstance(output, HybridReferencePreview)
            previews.append(output)
            packets.append(output.named_source_context)
        assert packets[0] is None and packets[2] is None
        first_packet = packets[1]
        assert first_packet is not None
        (unique,) = first_packet.targets
        assert unique.status == "unique_role_candidate" and unique.span.text == "Linden"
        (prior,) = unique.candidates
        assert prior.span.text == "Mira Linden" and prior.paragraph_ordinal == 0
        (role,) = prior.qualified_roles
        assert (
            role.title.text == "director"
            and role.organization is not None
            and role.organization.text == "Northstar"
        )
        last_packet = packets[3]
        assert last_packet is not None
        (ambiguous,) = last_packet.targets
        assert ambiguous.status == "ambiguous"
        assert {entry.span.text for entry in ambiguous.candidates} == {
            "Mira Linden",
            "Linden",
            "Leona Linden",
        }
        assert all(entry.paragraph_ordinal < 3 for entry in ambiguous.candidates)
        first_graph = read_committed_graph_prefix(
            before[0].checkpoint.ingestion_run_id, ledger, archive
        )
        replay_graph = read_committed_graph_prefix(
            retry[0].checkpoint.ingestion_run_id, ledger, archive
        )
        assert [d.identity.receipt_sha256 for d in first_graph.deltas] == [
            d.identity.receipt_sha256 for d in replay_graph.deltas
        ]
        (decision,) = previews[1].named_source_decisions
        assert decision.verdict is not None and decision.verdict.value == verdict
        assert not previews[3].named_source_decisions
        working = project_working_graph(before[0].checkpoint.ingestion_run_id, ledger, archive)
        assert working.identities.mentions == first_graph.identities.mentions
        assert working.identities.redirects == first_graph.identities.redirects
        assert working.identities.legacy_candidate_mappings
        with pytest.raises(ValueError, match="latest-state named source"):
            project_local_identities(before[0].checkpoint.ingestion_run_id, ledger, archive)
        original_receipts = load_committed_paragraph_receipts(
            before[0].checkpoint.ingestion_run_id, ledger, archive
        )
        original_first = original_receipts[0]
        receipt = original_receipts[1]
        manifest = load_hybrid_pipeline_policy_manifest(receipt.receipt.policy_manifest_id, archive)
        forged_values = previews[1].model_dump(mode="json", exclude={"id"})
        forged_values.pop("named_source_decisions")
        forged_values["traces"] = [
            trace.model_dump(mode="json")
            for trace in previews[1].traces
            if trace.id != decision.trace_id
        ]
        forged = build_hybrid_reference_preview_record(**forged_values)
        with pytest.raises(ValueError, match="exact named source judgment coverage"):
            verify_named_source_decisions(forged, manifest, receipt.bundle, ledger, archive)
        assert first_graph.identities == replay_graph.identities.model_copy(
            update={"ingestion_run_id": first_graph.identities.ingestion_run_id}
        )
        if verdict != "supported":
            assert not first_graph.identities.redirects
            assert not ledger.list_assertions()
            return
        # Distinct exact occurrence, one actual provisional binding, no accepted truth.
        (binding,) = first_graph.identities.redirects
        assert binding.basis == "contextual_named_reference"
        assert binding.to_entity_id == prior.provisional_entity_id
        assert binding.available_by_paragraph_ordinal == 1
        assert binding.from_entity_id != binding.to_entity_id
        assert binding.contextual_named_trace_id == decision.trace_id
        assert binding in first_graph.deltas[1].identity.redirects
        assert not ledger.list_assertions()

        # A genuine foreign same-runtime response plus edited row digest may
        # not substitute the original immutable named judgement.
        real_run = ledger.get_model_run
        run = real_run(decision.model_run_id)
        assert run is not None
        other = next(
            item
            for item in ledger.list_model_runs()
            if item.id != run.id
            and item.runtime_identity == run.runtime_identity
            and item.output_digest is not None
            and item.output_digest != run.output_digest
        )
        real_raw = archive.read_model_run_output
        foreign_raw = real_raw(other.id)
        rewritten = run.model_copy(update={"output_digest": other.output_digest})
        target_id = run.id

        def changed_run(record_id: str) -> ModelRun | None:
            return rewritten if record_id == target_id else real_run(record_id)

        def changed_raw(record_id: str) -> bytes:
            return foreign_raw if record_id == target_id else real_raw(record_id)

        with monkeypatch.context() as patch:
            patch.setattr(ledger, "get_model_run", changed_run)
            patch.setattr(archive, "read_model_run_output", changed_raw)
            with pytest.raises(ValueError, match="exact retained execution"):
                read_committed_graph_prefix(before[0].checkpoint.ingestion_run_id, ledger, archive)

    def approve_occurrence(name: str, kind: IdentityOccurrenceKind, proposal_id: str) -> None:
        member = next(
            row
            for row in first_graph.identities.mentions
            if row.paragraph_ordinal == 0 and row.occurrence.observed_name == name
        )
        location = member.occurrence.evidence.location
        view = next(v for v in original_first.bundle.text_views if v.id == location.text_view_id)
        choices = ingested_grounding_candidates(
            text=original_first.source_text,
            representation_id=location.representation_id,
            paragraph_node_id=original_first.node.id,
            stage_outputs={
                stage.value: output for stage, output in original_first.stage_outputs.items()
            },
        )
        (choice,) = tuple(
            c
            for c in choices
            if (
                original_first.node.start_char + c.start,
                original_first.node.start_char + c.end,
                c.exact_text,
            )
            == (location.start_char, location.end_char, name)
        )
        now = datetime.now(UTC)
        proposed = propose_reviewed_identity_occurrence(
            choice,
            IdentityOccurrenceProposalInput(
                identity_kind=kind,
                decision="new_identity",
                existing_identity_id=None,
                identity_name=name,
                source_id=member.occurrence.evidence.source_id,
                document_id=member.occurrence.evidence.document_id,
                representation_id=location.representation_id,
                text_view_id=location.text_view_id,
                text_view_digest=view.content_digest,
                start_char=location.start_char,
                end_char=location.end_char,
                exact_text=name,
                node_id=original_first.node.id,
            ),
            node_start_char=original_first.node.start_char,
            proposal_id=proposal_id,
            now=now,
        )
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            ledger.save_proposed_change(proposed)
            accept_identity_occurrence(proposed, ledger, agent="fixture-reviewer", now=now)

    def repeat() -> list[HybridParagraphProgress]:
        progress: list[HybridParagraphProgress] = []
        err = StringIO()
        assert (
            ingest_user_file(
                config_path=config,
                source_file_path=PDF_FIXTURE,
                source_url="https://example.test/named-source-context",
                named_source_context_requested=True,
                paragraph_progress=progress.append,
                stdout=StringIO(),
                stderr=err,
            )
            == 0
        ), err.getvalue()
        return progress

    # Unrelated identity authority changes the pinned base, but not the exact
    # eligible named packet. No additional bounded judgment or HP1 execution.
    approve_occurrence("Northstar", IdentityOccurrenceKind.ORGANIZATION, "pcg_" + "a" * 24)
    unrelated = repeat()
    assert all(item.receipt_reused for item in unrelated)
    assert len(named_calls) == 1
    # A later authentic review of the earlier full-name occurrence changes
    # eligible prior authority. New same-static Work misses its old packet;
    # old pinned Run still replays exactly, no backdated identity change.
    approve_occurrence("Mira Linden", IdentityOccurrenceKind.ACTOR, "pcg_" + "b" * 24)
    changed = repeat()
    assert changed[0].receipt.id == before[0].receipt.id
    assert not changed[1].receipt_reused
    assert changed[1].receipt.id != before[1].receipt.id
    assert changed[1].receipt.input_fingerprint == before[1].receipt.input_fingerprint
    assert changed[1].receipt.stages[0].output_id == before[1].receipt.stages[0].output_id
    assert changed[1].receipt.stages[0].output_sha256 == before[1].receipt.stages[0].output_sha256
    assert len(named_calls) == 1  # an accepted prior identity is not a new provisional judgment
    changed_stage = changed[1].receipt.stages[1]
    assert changed_stage.output_id is not None
    _, changed_hp2 = read_hybrid_stage_output(
        HybridStageId.HP2_REFERENCES, changed_stage.output_id, archive
    )
    assert isinstance(changed_hp2, HybridReferencePreview)
    assert changed_hp2.named_source_context is not None
    (changed_target,) = changed_hp2.named_source_context.targets
    assert changed_target.status == "unsupported"
    (reviewed_prior,) = changed_target.candidates
    assert reviewed_prior.authority == "accepted_occurrence"
    assert reviewed_prior.authority_reference_ids and reviewed_prior.qualified_roles
    assert reviewed_prior.provisional_entity_id == prior.provisional_entity_id
    assert reviewed_prior.current_entity_id != prior.current_entity_id
    assert not changed_hp2.named_source_decisions
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert (
            read_committed_graph_prefix(before[0].checkpoint.ingestion_run_id, ledger, archive)
            == first_graph
        )
        new_graph = read_committed_graph_prefix(
            changed[0].checkpoint.ingestion_run_id, ledger, archive
        )
        assert new_graph.base_sha256 != first_graph.base_sha256
        old_working = project_working_graph(before[0].checkpoint.ingestion_run_id, ledger, archive)
        new_working = project_working_graph(changed[0].checkpoint.ingestion_run_id, ledger, archive)
        assert old_working.identities.mentions == first_graph.identities.mentions
        assert old_working.identities.redirects == first_graph.identities.redirects
        assert old_working.base_sha256 == first_graph.base_sha256
        assert old_working.current_head_sha256 == new_working.base_sha256
        assert new_working.identities.mentions == new_graph.identities.mentions
        assert new_working.identities.redirects == new_graph.identities.redirects
        assert not any(
            r.basis == "contextual_named_reference" for r in new_graph.identities.redirects
        )
        # Genuine old receipt A with a perfectly valid judgment cannot bind
        # against the new original pinned prefix after the relevant review.
        new_validated = load_committed_paragraph_receipts(
            changed[0].checkpoint.ingestion_run_id, ledger, archive
        )
        fold = open_committed_graph_fold(changed[0].checkpoint.ingestion_run_id, ledger, archive)
        fold.enable_named_source_context()
        source_id = new_graph.deltas[0].source_id
        cp = changed[0].checkpoint
        prepared = fold.prepare(cp, new_validated[0], source_id=source_id, ledger=ledger)
        assert cp.graph_delta_sha256 is not None
        fold.apply(prepared, cp.graph_delta_sha256)
        stale = replace(
            changed[1].checkpoint,
            receipt_id=before[1].receipt.id,
            receipt_sha256=before[1].checkpoint.receipt_sha256,
            graph_delta_sha256=None,
        )
        with pytest.raises(ValueError, match="exact committed source prefix"):
            fold.prepare(stale, original_receipts[1], source_id=source_id, ledger=ledger)
        assert not ledger.list_assertions()


@pytest.mark.parametrize(
    "case",
    (
        "prefix",
        "postposed",
        "neutral",
        "nearby",
        "non_role",
        "determiner",
        "determiner_neutral",
        "modifier",
        "det_foreign_head",
        "competing_org",
        "prefix_overlap",
        "prefix_overlap_neutral",
        "prefix_overlap_legacy",
    ),
)
def test_native_role_assignment_has_one_standing_fact_and_exact_review_witness(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    from kotekomi_application.document_proposal_replay import exact_document_proposal_key
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_application.semantic_proposition import (
        NaturalLanguageInferenceExecution,
        NaturalLanguageInferenceInput,
    )
    from kotekomi_pipelines.hybrid_document_ingestion import (
        _FixtureNli,  # pyright: ignore[reportPrivateUsage]
    )

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    legacy_overlap = case == "prefix_overlap_legacy"
    if legacy_overlap:
        from kotekomi_application import hybrid_event_semantics_preview as event_owner
        from kotekomi_pipelines import hybrid_document_ingestion as ingestion_owner

        case = "prefix_overlap"
        for owner in (event_owner, ingestion_owner):
            monkeypatch.setattr(
                owner, "HYBRID_EVENT_SEMANTICS_POLICY_ID", "hybrid_event_semantics_v22"
            )
            monkeypatch.setattr(owner, "NATIVE_LITERAL_ROLE_POLICY_ID", "native_literal_roles_v5")

    if case in ("postposed", "non_role"):
        source = (
            "Mira, the regional director, announced a plan."
            if case == "postposed"
            else "Mira, a cheerful tourist, announced a plan."
        )
        rows = [
            ("Mira", "PROPN", "nsubj", 7),
            (",", "PUNCT", "punct", 5),
            ("the", "DET", "det", 5),
            ("regional", "ADJ", "amod", 5),
            ("director", "NOUN", "appos", 1),
            (",", "PUNCT", "punct", 1),
            ("announced", "VERB", "root", 0),
            ("a", "DET", "det", 9),
            ("plan", "NOUN", "obj", 7),
            (".", "PUNCT", "punct", 7),
        ]
        names = ("Mira",)
        expected_title = "the regional director" if case == "postposed" else "a cheerful tourist"
        if case == "non_role":
            rows[2:5] = [
                ("a", "DET", "det", 5),
                ("cheerful", "ADJ", "amod", 5),
                ("tourist", "NOUN", "appos", 1),
            ]
    elif case in (
        "determiner",
        "determiner_neutral",
        "modifier",
        "det_foreign_head",
        "competing_org",
    ):
        prefix = "former" if case == "modifier" else "the"
        organizations = ("Northstar", "Harbor") if case == "competing_org" else ("Northstar",)
        description = " ".join((prefix, *organizations, "director"))
        source = f"Mira, {description}, announced a plan."
        descriptor_index = 4 + len(organizations)
        verb_index = descriptor_index + 2
        prefix_head = 4 if case == "det_foreign_head" else descriptor_index
        rows = [
            ("Mira", "PROPN", "nsubj", verb_index),
            (",", "PUNCT", "punct", descriptor_index),
            (
                prefix,
                "ADJ" if case == "modifier" else "DET",
                "amod" if case == "modifier" else "det",
                prefix_head,
            ),
            *((name, "PROPN", "compound", descriptor_index) for name in organizations),
            ("director", "NOUN", "appos", 1),
            (",", "PUNCT", "punct", 1),
            ("announced", "VERB", "root", 0),
            ("a", "DET", "det", verb_index + 2),
            ("plan", "NOUN", "obj", verb_index),
            (".", "PUNCT", "punct", verb_index),
        ]
        names = ("Mira", *organizations)
        expected_title = "director" if case in ("determiner", "determiner_neutral") else description
    elif case == "nearby":
        source = "Northstar praised Mira."
        rows = [
            ("Northstar", "PROPN", "nsubj", 2),
            ("praised", "VERB", "root", 0),
            ("Mira", "PROPN", "obj", 2),
            (".", "PUNCT", "punct", 2),
        ]
        names = ("Northstar", "Mira")
        expected_title = None
    else:
        source = "Northstar director Mira announced a plan."
        rows = [
            ("Northstar", "PROPN", "compound", 2),
            ("director", "NOUN", "nmod:desc", 3),
            ("Mira", "PROPN", "nsubj", 4),
            ("announced", "VERB", "root", 0),
            ("a", "DET", "det", 6),
            ("plan", "NOUN", "obj", 4),
            (".", "PUNCT", "punct", 4),
        ]
        names = ("Northstar", "Mira")
        if case in ("prefix_overlap", "prefix_overlap_neutral"):
            names = (*names, "Northstar director Mira")
        expected_title = "director"
    organization_expected = case in (
        "prefix",
        "neutral",
        "determiner",
        "determiner_neutral",
        "prefix_overlap",
        "prefix_overlap_neutral",
    )
    verb = "praised" if case == "nearby" else "announced"
    analyzer = AppositionAnalyzer(source, rows, "praise" if case == "nearby" else "announce")
    install_ingestion_analysis_fixtures(monkeypatch, analyzer=analyzer, event_verb=verb)
    kinds = {"Mira": "person", "Northstar director Mira": "person"}
    _install_apposition_source(monkeypatch, source, names, kinds=kinds)
    previous = FixtureModelTaskRuntime.run_model_task
    hypotheses: list[str] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if task.task_type == "hybrid_mention_boundary_adjudication" and case in (
            "prefix_overlap",
            "prefix_overlap_neutral",
        ):
            labels = [
                line.split(" |")[0]
                for line in task.rendered_input.decode().splitlines()
                if line.startswith("c") and line.endswith(" |")
            ]
            return replace(
                reply, raw_output="\n".join(f"{label} | complete" for label in labels).encode()
            )
        if task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3":
            for name in names:
                if f"candidate_text: {name}" in task.rendered_input.decode().splitlines():
                    kind = kinds.get(name, "organization")
                    return replace(
                        reply,
                        raw_output=(
                            "referentiality: specific_entity\n"
                            f"contextual_kind: {kind}\n"
                            "discourse_role: participant\nsupport: s1\n"
                        ).encode(),
                    )
        if case in ("prefix_overlap", "prefix_overlap_neutral") and not legacy_overlap:
            if task.task_type == "hybrid_event_presentation":
                return replace(
                    reply,
                    raw_output=(
                        b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
                        b"reason: Fixture exact outer statement.\n"
                    ),
                )
            if task.task_type == "hybrid_semantic_source_support":
                return replace(
                    reply, raw_output=b"outcome: directly_supported\nreason: Fixture source."
                )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        if task.task_type == "hybrid_standing_fact_qualification":
            (line,) = [
                x
                for x in task.rendered_input.decode().splitlines()
                if x.startswith("complete_proposition_json: ")
            ]
            hypotheses.append(json.loads(line.split(": ", 1)[1]))
            return replace(
                reply,
                raw_output=(
                    b"outcome: unsupported\nreason: A tourist is not the stated position."
                    if case == "non_role"
                    else b"outcome: supported_standing_fact\nreason: Fixture source."
                ),
            )
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    original_nli = _FixtureNli.classify

    def nli(
        runtime: _FixtureNli, request: NaturalLanguageInferenceInput
    ) -> NaturalLanguageInferenceExecution:
        result = original_nli(runtime, request)
        if (
            case in ("neutral", "determiner_neutral", "prefix_overlap_neutral")
            and "holding the position" in request.hypothesis
        ):
            return replace(result, entailment_score=0.01, neutral_score=0.98)
        return result

    monkeypatch.setattr(_FixtureNli, "classify", nli)

    from typing import Any

    from kotekomi_application import hybrid_standing_facts as standing_owner

    qualify = standing_owner._qualify_standing_fact_draft  # pyright: ignore[reportPrivateUsage]
    qualified_observations: list[tuple[str, str, str, str, str | None, str | None, str | None]] = []

    def observe_qualification(**kwargs: Any):
        observation = qualify(**kwargs)
        qualified_observations.append(
            (
                observation.draft.id,
                observation.proposition.id,
                observation.proposition.text,
                observation.model_run_id,
                observation.qualification.id if observation.qualification else None,
                observation.nli_observation.id if observation.nli_observation else None,
                observation.proposition_decision.id if observation.proposition_decision else None,
            )
        )
        return observation

    monkeypatch.setattr(standing_owner, "_qualify_standing_fact_draft", observe_qualification)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        if verb not in window:
            return ()
        index = window.index(verb)
        return (
            (
                PredicateRoleInterval(label="ARG0", start=0, end=index),
                PredicateRoleInterval(label="PRED", start=index, end=index + 1),
                PredicateRoleInterval(label="ARG1", start=index + 1, end=len(window) - 1),
            ),
        )

    fixture = install_predicate_argument_fixture(monkeypatch, tmp_path, frames)
    config = fixture.config_on()
    args = [
        "--config",
        str(config),
        "ingest",
        str(PDF_FIXTURE),
        "--url",
        "https://example.test/source-role",
    ]
    assert cli.main(args) == 0
    assert capsys.readouterr().err == ""
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (ingestion,) = ledger.list_ingestion_runs()
        (checkpoint,) = ledger.list_ingestion_paragraph_checkpoints(ingestion.id)
        receipt = hybrid_paragraph_receipt_from_bytes(
            archive.read_hybrid_paragraph_receipt(checkpoint.receipt_id)
        )
        stage = receipt.stages[-1]
        assert stage.output_id is not None
        plan = load_standing_fact_plan(stage.output_id, ledger, archive)
        assert len(qualified_observations) == len(plan.propositions)
        assert {item[0] for item in qualified_observations} == {
            p.subject_record_id for p in plan.propositions
        }
        assert {item[1] for item in qualified_observations} == {p.id for p in plan.propositions}
        assert [item[2] for item in qualified_observations] == hypotheses
        assert {item[3] for item in qualified_observations} <= set(plan.model_run_ids)
        assert {item[4] for item in qualified_observations if item[4] is not None} == {
            q.id for q in plan.qualifications
        }
        assert {item[5] for item in qualified_observations if item[5] is not None} == {
            n.id for n in plan.nli_observations
        }
        assert {item[6] for item in qualified_observations if item[6] is not None} == {
            d.id for d in plan.proposition_decisions
        }
        drafts = [
            draft for draft in plan.drafts if getattr(draft, "role_assignment", None) is not None
        ]
        assert len(drafts) == int(expected_title is not None)
        pending = [
            change
            for change in ledger.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
            and isinstance(record := change.proposed_json.get("record"), dict)
            and record.get("relation_label") == "role assignment"
        ]
        proposed = expected_title is not None and case not in (
            "neutral",
            "determiner_neutral",
            "prefix_overlap_neutral",
            "non_role",
        )
        assert len(pending) == int(proposed)
        assert not ledger.list_assertions()
        from kotekomi_application.committed_graph_delta import (
            open_committed_graph_fold,
            read_committed_graph_prefix,
        )
        from kotekomi_application.hybrid_document_orchestration import HybridStageId
        from kotekomi_application.ingestion_inspection_reader import (
            load_committed_paragraph_receipt_bindings,
        )

        graph = read_committed_graph_prefix(ingestion.id, ledger, archive)
        if case in ("prefix_overlap", "prefix_overlap_neutral"):
            from kotekomi_application.hybrid_event_semantics_preview import (
                load_hybrid_event_semantics_preview,
            )

            hp6 = next(
                stage
                for stage in receipt.stages
                if stage.stage_id == HybridStageId.HP6_EVENT_SEMANTICS
            )
            assert hp6.output_id is not None
            event_preview = load_hybrid_event_semantics_preview(hp6.output_id, ledger, archive)
            assert event_preview.route_policy_id == (
                "hybrid_event_semantics_v22" if legacy_overlap else "hybrid_event_semantics_v26"
            )
            assert len(event_preview.direct_assessments) == int(not legacy_overlap)
            assert len(graph.qualified_event_neighborhoods) == int(not legacy_overlap)
            if not legacy_overlap:
                (assessment,) = event_preview.direct_assessments
                assert assessment.bound.subject.text == "Northstar director Mira"
                assert assessment.bound.subject_name is not None
                assert assessment.bound.subject_name.text == "Mira"
                assert assessment.bound.object.text == "a plan"
                (claim,) = tuple(
                    ProposedAssertion.model_validate_json(
                        json.dumps(change.proposed_json["record"])
                    )
                    for change in ledger.list_proposed_changes()
                    if change.proposed_json.get("record_type") == "Assertion"
                    and isinstance(value := change.proposed_json.get("record"), dict)
                    and value.get("relation_label") == "announce"
                )
                assert claim.object_value == "a plan"
                assert not ledger.list_assertions()
                if case == "prefix_overlap":
                    from kotekomi_application.hybrid_event_semantics import (
                        build_hybrid_event_semantics_preview,
                        canonical_hybrid_event_semantics_preview_bytes,
                        native_literal_binding_matches_route,
                    )
                    from kotekomi_application.hybrid_event_semantics_preview import (
                        _admit_direct_source_candidate,  # pyright: ignore[reportPrivateUsage]
                        _compatible_native_subject_names,  # pyright: ignore[reportPrivateUsage]
                        _direct_name_candidates,  # pyright: ignore[reportPrivateUsage]
                        _load_context,  # pyright: ignore[reportPrivateUsage]
                    )
                    from kotekomi_application.hybrid_event_trigger_preview import (
                        replay_hybrid_event_trigger_lineage,
                    )
                    from kotekomi_application.hybrid_mention_interpretation import ContextualKind

                    assert native_literal_binding_matches_route(
                        "native_literal_roles_v5", "hybrid_event_semantics_v22"
                    )
                    assert native_literal_binding_matches_route(
                        "native_literal_roles_v6", "hybrid_event_semantics_v23"
                    )
                    assert not native_literal_binding_matches_route(
                        "native_literal_roles_v5", "hybrid_event_semantics_v23"
                    )
                    assert not native_literal_binding_matches_route(
                        "native_literal_roles_v6", "hybrid_event_semantics_v22"
                    )
                    assert native_literal_binding_matches_route(
                        "native_literal_roles_v7", "hybrid_event_semantics_v24"
                    )
                    assert not native_literal_binding_matches_route(
                        "native_literal_roles_v7", "hybrid_event_semantics_v23"
                    )
                    assert not native_literal_binding_matches_route(
                        "native_literal_roles_v6", "hybrid_event_semantics_v24"
                    )
                    assert native_literal_binding_matches_route(
                        "native_literal_roles_v8", "hybrid_event_semantics_v25"
                    )
                    assert not native_literal_binding_matches_route(
                        "native_literal_roles_v8", "hybrid_event_semantics_v24"
                    )
                    assert not native_literal_binding_matches_route(
                        "native_literal_roles_v7", "hybrid_event_semantics_v25"
                    )
                    fields = {
                        field: getattr(event_preview, field)
                        for field in type(event_preview).model_fields
                    }
                    forged = build_hybrid_event_semantics_preview(
                        **{**fields, "route_policy_id": "hybrid_event_semantics_v22"}
                    )
                    payload = canonical_hybrid_event_semantics_preview_bytes(forged)
                    archive.put_hybrid_event_semantics_preview(
                        forged, payload, sha256(payload).hexdigest()
                    )
                    with pytest.raises(
                        ValueError, match="Specialist literal presentation route policy differs"
                    ):
                        load_hybrid_event_semantics_preview(forged.id, ledger, archive)
                    context = _load_context(
                        replay_hybrid_event_trigger_lineage(
                            event_preview.parent_preview_id, archive
                        ),
                        ledger,
                    )
                    source_event = next(
                        item
                        for item in event_preview.source_grounded_events
                        if item.id == assessment.source_grounded_event_id
                    )
                    trigger = context.triggers[source_event.trigger_id]
                    segment = context.segments[trigger.source_segment_id]
                    admitted = _direct_name_candidates(context, source_event, trigger)
                    groups = _compatible_native_subject_names(context, trigger, segment, admitted)
                    assert tuple({span.text for span in group} for group in groups) == (
                        {"Mira", "Northstar director Mira"},
                    )
                    plain = next(candidate for candidate, _ in admitted if candidate.text == "Mira")
                    # Pure input adverse only: no forged HP2 preview is persisted.
                    conflict = tuple(
                        (
                            candidate,
                            ContextualKind.ORGANIZATION if candidate.id == plain.id else kind,
                        )
                        for candidate, kind in admitted
                    )
                    assert not _compatible_native_subject_names(context, trigger, segment, conflict)
                    held_context = replace(
                        context,
                        references=context.references.model_copy(
                            update={"named_source_overflow_mention_ids": (plain.id,)}
                        ),
                    )
                    assert not _compatible_native_subject_names(
                        held_context, trigger, segment, admitted
                    )
                    unclear = tuple(
                        (
                            candidate.model_copy(update={"type_hints": (ContextualKind.UNCLEAR,)})
                            if candidate.id == plain.id
                            else candidate,
                            kind,
                        )
                        for candidate, kind in admitted
                    )
                    assert (
                        _compatible_native_subject_names(context, trigger, segment, unclear)
                        == groups
                    )
                    assert (
                        _admit_direct_source_candidate(
                            context,
                            source_event,
                            trigger,
                            segment.support_target.exact_text,
                            assessment.bound,
                            assessment.linguistic_trace_id,
                            name_candidates=unclear,
                        )
                        is None
                    )

            actors = {
                m.occurrence.observed_name: m
                for m in graph.identities.mentions
                if m.occurrence.record_type == "Actor"
            }
            assert set(actors) == {"Northstar director Mira", "Mira"}
            full, plain = actors["Northstar director Mira"], actors["Mira"]
            assert (
                full.mention_id != plain.mention_id
                and full.provisional_entity_id != plain.provisional_entity_id
            )
            assert (full.current_entity_id == plain.current_entity_id) == (case == "prefix_overlap")
            assert graph.deltas[0].schema_version == "committed_graph_delta_v3"
            if case == "prefix_overlap":
                from kotekomi_application.hybrid_standing_facts import (
                    qualified_standing_fact_members,
                )
                from kotekomi_application.local_identity_projection import (
                    LocalIdentityAuthority,
                    qualified_role_source_aliases,
                )

                (redirect,) = graph.identities.redirects
                assert redirect.basis == "qualified_role_source_alias"
                assert redirect.to_entity_id == plain.provisional_entity_id
                assert full.display_name == plain.display_name == "Mira"
                assert redirect.qualified_role_alias is not None
                proof = redirect.qualified_role_alias
                assert (
                    proof.role_mention_id == full.mention_id
                    and proof.subject_mention_id == plain.mention_id
                )
                assert (
                    proof.source_role.text == "Northstar director Mira"
                    and proof.subject.text == "Mira"
                )
                assert proof.witness.title.text == "director"
                ((durable_checkpoint, validated),) = load_committed_paragraph_receipt_bindings(
                    ingestion.id, ledger, archive
                )
                assert validated.qualified_role_identity_enabled
                from kotekomi_application.hybrid_document_orchestration import (
                    QUALIFIED_ROLE_IDENTITY_POLICY_ID,
                    load_hybrid_pipeline_policy_manifest,
                    qualified_role_identity_enabled,
                )

                manifest = load_hybrid_pipeline_policy_manifest(
                    validated.receipt.policy_manifest_id, archive
                )
                assert qualified_role_identity_enabled(manifest)
                pin = next(
                    p for p in manifest.pins if p.identity == QUALIFIED_ROLE_IDENTITY_POLICY_ID
                )
                for wrong in (
                    pin.model_copy(update={"identity": "qualified_role_identity_alias_v9"}),
                    pin.model_copy(update={"sha256": "0" * 64}),
                ):
                    altered = manifest.model_copy(
                        update={"pins": tuple(wrong if p == pin else p for p in manifest.pins)}
                    )
                    with pytest.raises(ValueError, match="Qualified role identity policy"):
                        qualified_role_identity_enabled(altered)
                assert ingestion.source_id is not None
                fold = open_committed_graph_fold(ingestion.id, ledger, archive)
                with pytest.raises(ValueError, match="pinned qualified role identity policy"):
                    fold.prepare(
                        durable_checkpoint,
                        validated,
                        source_id=ingestion.source_id,
                        ledger=ledger,
                        schema_version="committed_graph_delta_v2",
                    )
                members = qualified_standing_fact_members(plan)
                # Reuse exact ordinary source-bound rows before the role redirect;
                # stronger or unresolved existing authority must never be overwritten.
                prior_full = full.model_copy(
                    update={
                        "authority": LocalIdentityAuthority.PROVISIONAL,
                        "current_entity_id": full.provisional_entity_id,
                        "display_name": full.occurrence.observed_name,
                    }
                )
                base = {prior_full.mention_id: prior_full, plain.mention_id: plain}
                assert len(qualified_role_source_aliases(validated, base, members, {})) == 1
                for row in (prior_full, plain):
                    for authority in (
                        LocalIdentityAuthority.ACCEPTED_OCCURRENCE,
                        LocalIdentityAuthority.HELD,
                    ):
                        changed = base | {
                            row.mention_id: row.model_copy(update={"authority": authority})
                        }
                        assert qualified_role_source_aliases(validated, changed, members, {}) == ()
                assert qualified_role_source_aliases(validated, base, (), {}) == ()
                assert (
                    qualified_role_source_aliases(
                        validated,
                        base
                        | {
                            plain.mention_id: plain.model_copy(
                                update={"current_entity_id": "lid_foreign"}
                            )
                        },
                        members,
                        {},
                    )
                    == ()
                )
                assert (
                    qualified_role_source_aliases(validated, base, (*members, *members), {}) == ()
                )
            else:
                assert not graph.identities.redirects
        role_neighborhoods = [
            item
            for item in graph.qualified_standing_fact_neighborhoods
            if item.relation_label == "role assignment"
        ]
        assert len(role_neighborhoods) == int(proposed)
        if proposed:
            (neighborhood,) = role_neighborhoods
            assert neighborhood.subject.span.text == "Mira"
            assert neighborhood.subject.provisional_entity_id is not None
            assert neighborhood.role_title is not None
            assert neighborhood.role_title.text == expected_title
            assert neighborhood.relation_expression is None
            if not organization_expected:
                assert neighborhood.object.span.text == expected_title
                assert neighborhood.object.provisional_entity_id is None
                assert neighborhood.object.record_id is None
                assert neighborhood.object.binding_status == "literal"
            else:
                assert neighborhood.object.span.text == "Northstar"
                assert neighborhood.object.provisional_entity_id is not None
            assert neighborhood.status == "qualified_pending"
            assert neighborhood.epistemic_scope.value == "source_report"
            if case == "prefix":
                ((durable_checkpoint, validated),) = load_committed_paragraph_receipt_bindings(
                    ingestion.id, ledger, archive
                )
                assert ingestion.source_id is not None
                fold = open_committed_graph_fold(ingestion.id, ledger, archive)
                assert not fold.snapshot().qualified_standing_fact_neighborhoods
                (proposal,) = [
                    change
                    for change in plan.proposed_changes
                    if change.id == neighborhood.assertion_proposal_id
                ]
                body = json.loads(json.dumps(proposal.proposed_json))
                body["record"]["qualifiers"]["role_title"] = "invented title"
                altered = proposal.model_copy(update={"proposed_json": body})
                bad_plan = plan.model_copy(
                    update={
                        "proposed_changes": tuple(
                            altered if change.id == proposal.id else change
                            for change in plan.proposed_changes
                        )
                    }
                )
                forged = replace(
                    validated,
                    stage_outputs={
                        **validated.stage_outputs,
                        HybridStageId.HP10_STANDING_FACTS: bad_plan,
                    },
                )
                with pytest.raises(ValueError, match="Standing Fact"):
                    fold.prepare(
                        durable_checkpoint, forged, source_id=ingestion.source_id, ledger=ledger
                    )
                delta = fold.prepare(
                    durable_checkpoint, validated, source_id=ingestion.source_id, ledger=ledger
                )
                assert not fold.snapshot().qualified_standing_fact_neighborhoods
                assert durable_checkpoint.graph_delta_sha256 is not None
                fold.apply(delta, durable_checkpoint.graph_delta_sha256)
                assert fold.snapshot() == graph
                fold.apply(delta, durable_checkpoint.graph_delta_sha256)
                assert fold.snapshot() == graph
        if drafts:
            (draft,) = drafts
            proof = draft.role_assignment
            assert proof is not None and proof.title.text == expected_title
            assert draft.subject_text == "Mira"
            assert source[proof.title.start : proof.title.end] == proof.title.text
            assert (proof.organization is not None) == organization_expected
            if case in ("determiner", "determiner_neutral"):
                assert (
                    proof.leading_determiner is not None and proof.leading_determiner.text == "the"
                )
                assert proof.description.text == "the Northstar director"
                from kotekomi_application import hybrid_standing_facts as standing_owner
                from kotekomi_application.hybrid_proposed_changes import replay_hybrid_proposal_plan

                old_policy = plan.model_copy(update={"policy_id": "hybrid_standing_fact_v9"})
                with pytest.raises(ValueError, match="role determiner proof requires"):
                    standing_owner.StandingFactPlan.model_validate_json(
                        old_policy.model_dump_json()
                    )
                context = standing_owner._source_context(  # pyright: ignore[reportPrivateUsage]
                    replay_hybrid_proposal_plan(plan.parent_plan_id, ledger, archive)
                )
                omitted = plan.model_copy(
                    update={"drafts": tuple(d for d in plan.drafts if d.id != draft.id)}
                )
                with pytest.raises(
                    ValueError, match="lacks its exact native role determiner proof"
                ):
                    standing_owner._validate_rebound_relations(omitted, context)  # pyright: ignore[reportPrivateUsage]
            else:
                assert proof.leading_determiner is None
            assert len(hypotheses) == 1
            assert draft.relation_start is draft.relation_end is None
            assert next(d for d in plan.decisions if d.draft_id == draft.id).disposition.value == (
                "proposed" if proposed else "held"
            )
            if organization_expected:
                assert proof.organization is not None and proof.organization.text == "Northstar"
            if proposed:
                (claim,) = pending
                record = ProposedAssertion.model_validate_json(
                    json.dumps(claim.proposed_json["record"])
                )
                assert record.qualifiers == {"role_title": expected_title}
                assert record.subject_entity_id is not None
                assert str(record.subject_entity_id).startswith("act_")
                if proof.organization is None:
                    assert record.object_entity_id is None and record.object_value == expected_title
                else:
                    assert record.object_entity_id is not None and record.object_value is None
                    assert str(record.object_entity_id).startswith("org_")
                validate = validate_event_proposal_acceptance(
                    state / "kotekomi.db", state / "archive", ledger
                )
                validate(claim)
                for field in (
                    "title",
                    "native_proof",
                    *(("determiner",) if proof.leading_determiner else ()),
                ):
                    forged = json.loads(json.dumps(claim.proposed_json))
                    if field == "title":
                        forged["record"]["qualifiers"]["role_title"] = "invented title"
                    elif field == "determiner":
                        forged["hybrid_lineage"]["role_assignment"]["leading_determiner"][
                            "text"
                        ] = "not"
                    else:
                        forged["hybrid_lineage"]["role_assignment"]["native_raw_result_sha256"] = (
                            "0" * 64
                        )
                    with pytest.raises(ValueError):
                        validate(claim.model_copy(update={"proposed_json": forged}))
                lineage = claim.proposed_json["hybrid_lineage"]
                assert isinstance(lineage, dict)
                trace_ids = lineage["source_trace_ids"]
                assert isinstance(trace_ids, list)
                assert set(trace_ids) == {
                    proof.linguistic_trace_id,
                    proof.predicate_argument_trace_id,
                }
            elif case in ("neutral", "determiner_neutral"):
                assert any(
                    observation.neutral_score > observation.entailment_score
                    for observation in plan.nli_observations
                )
        assert not ledger.list_assertions()
        before = tuple(exact_document_proposal_key(p) for p in ledger.list_proposed_changes())
    from kotekomi_application.ingestion_inspection import build_profile
    from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

    (paragraph,) = load_paragraph_inputs(
        state / "kotekomi.db", state / "archive", ingestion_run_id=ingestion.id
    )
    profile = build_profile(
        text=paragraph.text,
        representation_id=paragraph.representation_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        node_start_char=paragraph.node_start_char,
        stage_outputs=paragraph.stage_outputs,
        bundle=paragraph.bundle,
    )
    # The same real ordinary receipt must be inspectable, independently of
    # whether a downstream assertion or role assignment was admitted.
    from kotekomi_adapters.extraction_view.render import profile_annotations

    native = [r for r in profile.records if r.record_type == "PredicateArgumentRoleCandidate"]
    assert {str(r.data["role_label"]) for r in native} == {"ARG0", "PRED", "ARG1"}
    assert all(r.data["authority"] == "source_candidate_only" for r in native)
    assert all(r.data["frame_status"] == "complete" for r in native)
    assert len({r.record_id for r in native}) == 3
    assert all(
        paragraph.text[span.start : span.end] == span.text for r in native for span in r.spans
    )
    # The ordinary HP4 observation already owns these exact roles. The live
    # reader must show them before HP6, then retain the same candidate identity.
    early_outputs = {
        stage: output
        for stage, output in paragraph.stage_outputs.items()
        if stage in {"hp1_mentions", "hp2_references", "hp3_grounding", "hp4_event_triggers"}
    }
    early = build_profile(
        text=paragraph.text,
        representation_id=paragraph.representation_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        node_start_char=paragraph.node_start_char,
        stage_outputs=early_outputs,
        bundle=paragraph.bundle,
    )
    early_roles = tuple(
        r for r in early.records if r.record_type == "PredicateArgumentRoleCandidate"
    )
    assert len(early_roles) == len(native) == 3
    assert [(r.record_id, r.spans, r.stage) for r in early_roles] == [
        (r.record_id, r.spans, "hp4_event_triggers") for r in native
    ]
    assert all(r.stage == "hp4_event_triggers" for r in early_roles)
    assert all(r.data["native_assessments"] == [] for r in early_roles)
    assert "hp6_event_semantics" not in early.present_stages
    early_annotations = {a.key: a for a in profile_annotations(early)}
    assert all(r.key in early_annotations for r in early_roles)
    if case == "prefix":
        from kotekomi_application.ingestion_debug_summary import (
            SnapshotOperation,
            build_debug_summary,
            resolve_copied_witness,
        )
        from kotekomi_application.ingestion_inspection import ParagraphSnapshot

        assert paragraph.context is not None
        full = replace(profile, artifacts=paragraph.artifacts)
        early = replace(
            early,
            artifacts=tuple(a for a in paragraph.artifacts if a.stage in early_outputs),
        )
        selected = early_roles[0]
        summary = build_debug_summary(
            early,
            ordinal=paragraph.ordinal,
            paragraph_status="processing",
            operation=SnapshotOperation(
                mode="ingestion",
                status="running",
                ingestion_run_id=paragraph.context.ingestion_run_id,
            ),
            visible_stages={selected.stage},
            selected_key=selected.key,
            context=replace(paragraph.context, receipt_id=None),
        )
        projection = {
            paragraph.ordinal: ParagraphSnapshot(
                paragraph.ordinal,
                1,
                full,
                paragraph.status,
                context=paragraph.context,
            )
        }
        current = next(r for r in native if r.record_id == selected.record_id)
        assert resolve_copied_witness(summary, (paragraph,), projections=projection) == (
            paragraph.ordinal,
            current,
        )
        for field, change in (
            ("trace_ids", ("xst_" + "0" * 24,)),
            ("data", {**selected.data, "raw_result_sha256": "0" * 64}),
        ):
            records = tuple(
                r.model_copy(update={field: change}) if r.record_id == selected.record_id else r
                for r in summary.records[selected.stage]
            )
            forged_summary = summary.model_copy(update={"records": {selected.stage: records}})
            with pytest.raises(ValueError, match="copied witness"):
                resolve_copied_witness(forged_summary, (paragraph,), projections=projection)
    subject_role = next(r for r in native if r.data["role_label"] == "ARG0")
    assert subject_role.data["value_head"] is not None
    if case == "prefix":
        value_head = subject_role.data["value_head"]
        assert isinstance(value_head, dict) and value_head["text"] == "Mira"
        links = subject_role.data["syntax_links"]
        assert isinstance(links, list)
        assert any(
            isinstance(link, dict) and link["dependency_relation"] == "nmod:desc" for link in links
        )
        assert {"Mira", "Northstar"} <= {span.text for span in subject_role.spans}
    annotations = {a.key: a for a in profile_annotations(profile)}
    assert all(
        "candidate" in annotations[r.key].label.casefold()
        and annotations[r.key].span == r.spans[0]
        and annotations[r.key].related_spans == r.spans[1:]
        for r in native
    )
    role_records = [r for r in profile.records if "role_assignment" in r.data]
    assert len(role_records) == int(expected_title is not None)
    if role_records:
        (view,) = role_records
        assert view.data["span_roles"] == (
            ["person", "title", "organization"] if organization_expected else ["person", "title"]
        )
        assert view.spans[0].text == "Mira" and view.spans[1].text == expected_title
        assert all(paragraph.text[span.start : span.end] == span.text for span in view.spans)
        assert view.data["disposition"] == ("proposed" if proposed else "held")
    if case == "prefix":
        # The review projection does not trust a rewrapped receipt even when its
        # display text and geometry have not changed.
        from kotekomi_application.hybrid_event_semantics import HybridEventSemanticsPreview
        from kotekomi_application.predicate_argument_receipt import PREDICATE_ARGUMENT_STAGE

        preview = paragraph.stage_outputs["hp6_event_semantics"]
        assert isinstance(preview, HybridEventSemanticsPreview)
        native_trace = next(t for t in preview.traces if t.stage_id == PREDICATE_ARGUMENT_STAGE)
        proof = native_trace.output["receipt"]
        assert isinstance(proof, dict)
        forged = native_trace.model_copy(
            update={
                "output": {
                    **native_trace.output,
                    "receipt": {**proof, "raw_result_sha256": "f" * 64},
                }
            }
        )
        changed = preview.model_copy(
            update={
                "traces": tuple(forged if t.id == native_trace.id else t for t in preview.traces)
            }
        )
        with pytest.raises(ValueError, match="Predicate argument"):
            build_profile(
                text=paragraph.text,
                representation_id=paragraph.representation_id,
                paragraph_node_id=paragraph.paragraph_node_id,
                node_start_char=paragraph.node_start_char,
                stage_outputs={**paragraph.stage_outputs, "hp6_event_semantics": changed},
                bundle=paragraph.bundle,
            )
        missing = preview.model_copy(
            update={"traces": tuple(t for t in preview.traces if t.id != native_trace.id)}
        )
        with pytest.raises(ValueError, match="earlier native observations"):
            build_profile(
                text=paragraph.text,
                representation_id=paragraph.representation_id,
                paragraph_node_id=paragraph.paragraph_node_id,
                node_start_char=paragraph.node_start_char,
                stage_outputs={**paragraph.stage_outputs, "hp6_event_semantics": missing},
                bundle=paragraph.bundle,
            )
    if case == "prefix":
        batches = fixture.batches
        assert cli.main(args) == 0
        assert capsys.readouterr().err == ""
        assert fixture.batches == batches
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            assert (
                tuple(exact_document_proposal_key(p) for p in ledger.list_proposed_changes())
                == before
            )


@pytest.mark.parametrize(
    "case",
    (
        "actual",
        "uncertain",
        "unsupported",
        "nli_neutral",
        "modal",
        "negated",
        "future",
        "modal_chain_hostile",
    ),
)
def test_native_finite_perfect_has_one_qualified_assertion_or_a_hold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    from kotekomi_application.hybrid_document_orchestration import HybridStageId
    from kotekomi_application.hybrid_event_semantics import HybridEventSemanticsPreview
    from kotekomi_application.ingestion_inspection_reader import load_committed_paragraph_receipts
    from kotekomi_application.linguistic_analysis import NATIVE_TOKEN_METADATA_POLICY_ID
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_application.semantic_proposition import (
        NATIVE_AUXILIARY_PRESENTATION_POLICY_ID,
        NaturalLanguageInferenceExecution,
        NaturalLanguageInferenceInput,
    )
    from kotekomi_pipelines.hybrid_document_ingestion import (
        _FixtureNli,  # pyright: ignore[reportPrivateUsage]
    )

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    auxiliary = {
        "modal": ("could", "have"),
        "modal_chain_hostile": ("could", "have"),
        "future": ("will", "have"),
        "negated": ("has", "not"),
    }.get(case, ("has",))
    words = ("Mira", *auxiliary, "publicly", "announced", "a", "plan", ".")
    source = " ".join(words[:-1]) + "."
    head = words.index("announced") + 1
    rows = [("Mira", "PROPN", "nsubj", head)]
    rows.extend(
        (
            word,
            "ADV" if word == "not" else "AUX",
            "advmod" if word == "not" else "aux",
            3 if case == "modal_chain_hostile" and word == "could" else head,
        )
        for word in auxiliary
    )
    rows.extend(
        [
            ("publicly", "ADV", "advmod", head),
            ("announced", "VERB", "root", 0),
            ("a", "DET", "det", head + 2),
            ("plan", "NOUN", "obj", head),
            (".", "PUNCT", "punct", head),
        ]
    )

    class PerfectAnalyzer(AppositionAnalyzer):
        native_metadata_policy = NATIVE_TOKEN_METADATA_POLICY_ID

        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            analyzed = super().analyze(request)
            tags = {
                "has": ("have", "VBZ", "Mood=Ind|Number=Sing|Person=3|Tense=Pres|VerbForm=Fin"),
                "have": (
                    ("have", "VBP", "Mood=Ind|Tense=Pres|VerbForm=Fin")
                    if case == "modal_chain_hostile"
                    else ("have", "VB", "VerbForm=Inf")
                ),
                "could": ("can", "MD", "VerbForm=Fin"),
                "will": ("will", "MD", "VerbForm=Fin"),
                "not": ("not", "RB", "Polarity=Neg"),
                "announced": ("announce", "VBN", "Tense=Past|VerbForm=Part"),
            }
            tokens = tuple(
                replace(
                    token,
                    lemma=tags[token.text][0],
                    xpos=tags[token.text][1],
                    ud_features=tags[token.text][2],
                )
                if token.text in tags
                else token
                for token in analyzed.tokens
            )
            return replace(
                analyzed, tokens=tokens, native_metadata_policy=self.native_metadata_policy
            )

    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=PerfectAnalyzer(source, rows, "announce"), event_verb="announced"
    )
    _install_apposition_source(monkeypatch, source, ("Mira",), kinds={"Mira": "person"})
    old_runtime = FixtureModelTaskRuntime.run_model_task
    present: list[bytes] = []
    support: list[bytes] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = old_runtime(runtime, task)
        if task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3":
            return replace(
                reply,
                raw_output=b"referentiality: specific_entity\ncontextual_kind: person\n"
                b"discourse_role: participant\nsupport: s1\n",
            )
        if task.task_type == "hybrid_event_presentation":
            present.append(task.rendered_input)
            return replace(
                reply,
                raw_output=(
                    "polarity: affirmed\n"
                    f"modality: {'uncertain' if case == 'uncertain' else 'actual'}\n"
                    "attribution: source_narrator\nreason: Fixture source presentation.\n"
                ).encode(),
            )
        if task.task_type == "hybrid_semantic_source_support":
            support.append(task.rendered_input)
            return replace(
                reply,
                raw_output=(
                    f"outcome: {'unsupported' if case == 'unsupported' else 'directly_supported'}\n"
                    "reason: Fixture source support.\n"
                ).encode(),
            )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    original_nli = _FixtureNli.classify

    def nli(
        runtime: _FixtureNli, request: NaturalLanguageInferenceInput
    ) -> NaturalLanguageInferenceExecution:
        result = original_nli(runtime, request)
        if case == "nli_neutral":
            return replace(result, entailment_score=0.01, neutral_score=0.98)
        return result

    monkeypatch.setattr(_FixtureNli, "classify", nli)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        i = window.index("announced")
        manner_start = i - (2 if case == "negated" else 1)
        return (
            (
                PredicateRoleInterval(
                    label="ARG0", start=0, end=2 if case == "modal_chain_hostile" else 1
                ),
                PredicateRoleInterval(label="PRED", start=i, end=i + 1),
                PredicateRoleInterval(label="ARGM-MNR", start=manner_start, end=i),
                PredicateRoleInterval(label="ARG1", start=i + 1, end=len(window) - 1),
            ),
        )

    config = install_predicate_argument_fixture(monkeypatch, tmp_path, frames).config_on()
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "ingest",
                str(PDF_FIXTURE),
                "--url",
                "https://example.test/finite-perfect",
            ]
        )
        == 0
    )
    assert capsys.readouterr().err == ""
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (run,) = ledger.list_ingestion_runs()
        (receipt,) = load_committed_paragraph_receipts(run.id, ledger, archive)
        hp6 = receipt.stage_outputs[HybridStageId.HP6_EVENT_SEMANTICS]
        assert isinstance(hp6, HybridEventSemanticsPreview)
        manifest = load_hybrid_pipeline_policy_manifest(receipt.receipt.policy_manifest_id, archive)
        assert any(pin.identity == NATIVE_AUXILIARY_PRESENTATION_POLICY_ID for pin in manifest.pins)
        pending = tuple(
            p
            for p in ledger.list_proposed_changes()
            if p.proposed_json.get("record_type") == "Assertion"
        )
        assert not ledger.list_assertions()
        if case in ("modal", "future", "negated", "modal_chain_hostile"):
            assert not present and not support and not pending and not hp6.direct_assessments
            return
        assert len(present) == 1 and b"predicate_expression | has publicly announced" in present[0]
        if case == "uncertain":
            assert not support and not pending and not hp6.direct_assessments
            return
        assert len(support) == 1 and b"A realized direct Event" in support[0]
        assert b"Mira has publicly announced a plan" in support[0]
        (assessment,) = hp6.direct_assessments
        assert assessment.auxiliary_presentation_policy == NATIVE_AUXILIARY_PRESENTATION_POLICY_ID
        assert assessment.proposition.text == source.rstrip(".")
        if case != "actual":
            assert not pending
            return
        (claim,) = pending
        asserted = ProposedAssertion.model_validate_json(json.dumps(claim.proposed_json["record"]))
        assert asserted.relation_label == "announce"
        assert asserted.object_value == "a plan"
        assert asserted.qualifiers["predicate_expression"] == "has publicly announced"
        assert asserted.qualifiers["modality"] == "actual"
        from kotekomi_pipelines.event_review_workflow import validate_event_proposals_acceptance

        validate_event_proposals_acceptance(state / "kotekomi.db", state / "archive", (claim.id,))


def _commit_literal_review_fixture(
    preview: ReviewPatchPlan,
    config: Path,
    db: Path,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    request = preview.request
    plan_path = tmp_path / "review-plan.json"
    plan_path.write_text(preview.model_dump_json(), encoding="utf-8")
    decision = ReviewPatchCommitInput(
        patch_id=request.patch_id,
        proof_proposal_id=request.proof_proposal_id,
        expected_board_revision_sha256=request.expected_revision_sha256,
        expected_plan_revision_sha256=preview.revision_sha256,
        decision="approve",
    )
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "review",
                "commit",
                "--plan",
                str(plan_path),
                "--patch",
                decision.patch_id,
                "--proof",
                decision.proof_proposal_id,
                "--revision",
                decision.expected_board_revision_sha256,
                "--plan-revision",
                decision.expected_plan_revision_sha256,
                "--decision",
                "approve",
                "--ledger-path",
                str(db),
                "--archive-path",
                str(db.parent / "archive"),
            ]
        )
        == 0
    )
    capsys.readouterr()


def _assert_literal_statement_reachability(
    db: Path,
    saved: Assertion,
    subject_name: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from unittest.mock import patch

    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

    graph_args = ["--ledger-path", str(db), "--format", "json"]
    assert cli.main(["retrieval", "build-graph", *graph_args]) == 0
    capsys.readouterr()
    for seed, entity_id in (
        (subject_name, saved.subject_entity_id),
        *((p.exact_text, p.entity_id) for p in saved.object_participants),
    ):
        with (
            patch.object(
                SQLiteLedgerRepository,
                "get_assertion",
                side_effect=AssertionError("snapshot already holds assertion"),
            ),
            patch.object(
                SQLiteLedgerRepository,
                "get_evidence_target",
                side_effect=AssertionError("snapshot already holds target"),
            ),
        ):
            assert (
                cli.main(
                    [
                        "retrieval",
                        "query-graph",
                        *graph_args,
                        "--seed",
                        seed,
                        "--maximum-hops",
                        "1",
                        "--maximum-hits",
                        "5",
                        "--context-profile",
                        "retrieval-validation-v1",
                    ]
                )
                == 0
            )
        output = json.loads(capsys.readouterr().out)
        assert output["selected_record_ids"] == [saved.id]
        (hit,) = output["hits"]
        assert hit["traversal_path"]["node_ids"] == [entity_id, saved.id]
        assert set(hit["terminal_evidence_target_ids"]) == set(saved.evidence_target_ids)
        if saved.source_locators:
            (evidence,) = hit["source_evidence"]
            assert evidence["evidence_assertion_id"] == saved.id
            assert evidence["status"] == saved.status.value
            assert evidence["source_authority"] == saved.source_authority.value
            assert evidence.get("attributed_to_id") == saved.attributed_to_id
            assert evidence["qualifiers"] == saved.qualifiers
            assert evidence.get("subject_entity_id") == saved.subject_entity_id
            assert evidence.get("source_relation") == (
                saved.source_relation.model_dump(mode="json") if saved.source_relation else None
            )
            assert evidence.get("subject_source") == (
                saved.subject_source.model_dump(mode="json") if saved.subject_source else None
            )
            assert evidence.get("literal_object_source") == (
                saved.literal_object_source.model_dump(mode="json")
                if saved.literal_object_source
                else None
            )
            assert evidence["object_participants"] == [
                p.model_dump(mode="json") for p in saved.object_participants
            ]
        else:
            assert "source_evidence" not in hit


@pytest.mark.parametrize(
    "swapped_roles,legacy_identity_policy,prior_approval",
    ((False, False, False), (True, False, False), (False, True, False), (False, False, True)),
)
def test_ordinary_qualified_report_keeps_recipient_and_reported_scope(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    swapped_roles: bool,
    legacy_identity_policy: bool,
    prior_approval: bool,
) -> None:
    from datetime import UTC, datetime
    from unittest.mock import patch

    from kotekomi_application.committed_graph_delta import (
        CommittedGraphPrefix,
        canonical_committed_graph_delta_bytes,
        committed_graph_delta_from_bytes,
        read_committed_graph_prefix,
    )
    from kotekomi_application.graph_patch_review import build_review_patch_board
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput, plan_review_patch
    from kotekomi_application.ingestion_inspection import HybridParagraphProgress
    from kotekomi_application.knowledge_graph_retrieval import build_knowledge_graph_retrieval_state
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_application.proposed_change_review import (
        ReviewProposedChangeInput,
        approve_proposed_change,
        reject_proposed_change,
    )
    from kotekomi_application.source_ranges import SourceRange

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    source = "Northstar told Harbor that it might open a clinic in May."
    rows = [
        ("Northstar", "PROPN", "nsubj", 2),
        ("told", "VERB", "root", 0),
        ("Harbor", "PROPN", "iobj", 2),
        ("that", "SCONJ", "mark", 7),
        ("it", "PRON", "nsubj", 7),
        ("might", "AUX", "aux", 7),
        ("open", "VERB", "ccomp", 2),
        ("a", "DET", "det", 9),
        ("clinic", "NOUN", "obj", 7),
        ("in", "ADP", "case", 11),
        ("May", "PROPN", "obl:tmod", 7),
        (".", "PUNCT", "punct", 2),
    ]

    analyzer = AppositionAnalyzer(source, rows, "tell", verb_lemmas={"open": "open"})
    names = ("Northstar", "Harbor")
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb=("told", "open"), subjects=names
    )
    _install_apposition_source(monkeypatch, source, names)
    previous = FixtureModelTaskRuntime.run_model_task

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if task.task_type == "hybrid_event_presentation":
            return replace(
                reply,
                raw_output=(
                    b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
                    b"reason: Fixture outer report.\n"
                ),
            )
        if task.task_type == "hybrid_semantic_source_support":
            return replace(
                reply, raw_output=b"outcome: directly_supported\nreason: Fixture source."
            )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        if "told" not in window:
            return ()
        expected = tuple(word for word, *_ in rows)
        assert window == expected
        specs = (
            (
                ("ARG0", 0, 1),
                ("PRED", 1, 2),
                ("ARG1" if swapped_roles else "ARG2", 2, 3),
                ("ARG2" if swapped_roles else "ARG1", 3, 11),
            ),
            (
                ("ARG0", 4, 5),
                ("ARGM-MOD", 5, 6),
                ("PRED", 6, 7),
                ("ARG1", 7, 9),
                ("ARGM-TMP", 9, 11),
            ),
        )
        return tuple(
            tuple(
                PredicateRoleInterval(label=label, start=start, end=end)
                for label, start, end in spec
            )
            for spec in specs
        )

    if legacy_identity_policy:
        from kotekomi_application.hybrid_document_orchestration import (
            QUALIFIED_ROLE_IDENTITY_POLICY_ID,
        )
        from kotekomi_pipelines import hybrid_document_ingestion as ingestion_owner

        policy_input = ingestion_owner._policy_input  # pyright: ignore[reportPrivateUsage]

        def legacy_policy(*args: object, **kwargs: object):
            original = policy_input(*args, **kwargs)  # pyright: ignore[reportArgumentType,reportCallIssue]
            return replace(
                original,
                pins=tuple(
                    pin
                    for pin in original.pins
                    if pin.identity != QUALIFIED_ROLE_IDENTITY_POLICY_ID
                ),
            )

        monkeypatch.setattr(ingestion_owner, "_policy_input", legacy_policy)
    fixture = install_predicate_argument_fixture(monkeypatch, tmp_path, frames)
    config = fixture.config_on()
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    visible: list[CommittedGraphPrefix] = []

    def paragraph_committed(progress: HybridParagraphProgress) -> None:
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            visible.append(
                read_committed_graph_prefix(progress.checkpoint.ingestion_run_id, ledger, archive)
            )

    err = StringIO()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/addressed-report",
        paragraph_progress=paragraph_committed,
        stdout=StringIO(),
        stderr=err,
    )
    assert result.ingestion_code == 0, err.getvalue()
    assert result.ingestion_run_id is not None and fixture.batches == 1
    (live,) = visible
    (neighborhood,) = live.qualified_event_neighborhoods
    (committed_delta,) = live.deltas
    assert committed_delta.schema_version == (
        "committed_graph_delta_v2" if legacy_identity_policy else "committed_graph_delta_v3"
    )
    assert committed_delta.qualified_addressed_reports == (
        () if swapped_roles else (neighborhood.addressed_report,)
    )
    assert neighborhood.literal_object.text == "Harbor that it might open a clinic in May"
    assert neighborhood.time is None and neighborhood.modality == "actual"
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        original = tuple(ledger.list_proposed_changes())
        original_tasks = tuple(item.id for item in ledger.list_extraction_tasks())
        original_models = tuple(item.id for item in ledger.list_model_runs())
        cold = read_committed_graph_prefix(result.ingestion_run_id, ledger, archive)
        assert cold == live
        board = build_review_patch_board(result.ingestion_run_id, ledger, archive)
        (review_patch,) = tuple(p for p in board.patches if p.source_kind == "direct_event")
        assert review_patch.proofs[0].neighborhood == neighborhood
        assert len(review_patch.dependency_proposal_ids) == (2 if swapped_roles else 3)
        proof = review_patch.proofs[0]
        assert tuple((p.exact_text, p.role) for p in proof.object_participants) == (
            () if swapped_roles else (("Harbor", "recipient"),)
        )
        assert not ledger.list_assertions() and not ledger.list_events()
        assert tuple(ledger.list_proposed_changes()) == original
    report = neighborhood.addressed_report
    if swapped_roles:
        assert report is None
        return
    assert report is not None and report.recipient.span.text == "Harbor"
    assert report.recipient.binding_status == "exact_occurrence"
    assert report.recipient.provisional_entity_id is not None
    assert report.content.span.text == "that it might open a clinic in May"
    assert report.content.modality_expression is not None
    assert report.content.modality_expression.text == "might"
    assert report.content.time_expression is not None
    assert report.content.time_expression.text == "in May"
    assert report.content.status == "reported_not_independently_asserted"

    # A second real ordinary capture carries the same source result without
    # starting another specialist/model Work item merely for graph encoding.
    reused_progress: list[HybridParagraphProgress] = []
    repeated = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/addressed-report",
        paragraph_progress=reused_progress.append,
        stdout=StringIO(),
        stderr=err,
    )
    assert repeated.ingestion_code == 0, err.getvalue()
    assert repeated.ingestion_run_id is not None and fixture.batches == 1
    (reused,) = reused_progress
    assert reused.receipt_reused
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert tuple(item.id for item in ledger.list_extraction_tasks()) == original_tasks
        assert tuple(item.id for item in ledger.list_model_runs()) == original_models
        replayed = read_committed_graph_prefix(repeated.ingestion_run_id, ledger, archive)
        (new_delta,) = replayed.deltas
        assert new_delta.qualified_addressed_reports is not None
        (new_report,) = new_delta.qualified_addressed_reports
        assert new_report.recipient.id == report.recipient.id
        assert new_report.recipient.span == report.recipient.span
        assert new_report.content == report.content
        assert new_report.predicate_argument_trace_id == report.predicate_argument_trace_id
        assert replayed.identities.receipt_ids == live.identities.receipt_ids
        assert replayed.delta_sha256s != live.delta_sha256s
        assert read_committed_graph_prefix(result.ingestion_run_id, ledger, archive) == live

    # The actual Ledger rejects rebinding its immutable checkpoint. Supply
    # adversarial checkpoint read results at that same existing trust boundary.
    source_bytes = canonical_committed_graph_delta_bytes(committed_delta)
    body = json.loads(source_bytes)
    body.pop("qualified_addressed_reports")
    with pytest.raises(ValueError, match="requires its addressed report"):
        committed_graph_delta_from_bytes(json.dumps(body).encode())
    bad_recipient = report.recipient.model_copy(
        update={
            "span": SourceRange(
                start=report.recipient.span.start,
                end=report.recipient.span.start + 3,
                text="Har",
            )
        }
    )
    forged_report = report.model_copy(update={"recipient": bad_recipient})
    for changed in (
        committed_delta.model_copy(update={"qualified_addressed_reports": ()}),
        committed_delta.model_copy(update={"qualified_addressed_reports": (forged_report,)}),
        # Genuine pinned graph shape from another Run, with exactly the same receipt.
        new_delta,
    ):
        payload = canonical_committed_graph_delta_bytes(changed)
        digest = sha256(payload).hexdigest()
        archive.put_committed_graph_delta(changed, payload, digest)
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            (checkpoint,) = ledger.list_ingestion_paragraph_checkpoints(result.ingestion_run_id)
            with (
                patch.object(
                    ledger,
                    "list_ingestion_paragraph_checkpoints",
                    return_value=(replace(checkpoint, graph_delta_sha256=digest),),
                ),
                pytest.raises(ValueError, match="exact validated paragraph proof"),
            ):
                read_committed_graph_prefix(result.ingestion_run_id, ledger, archive)

    # Independently verified historic v1 encoding has no report field. The
    # same Source proof still exposes the role, without changing the old bytes.
    legacy = committed_delta.model_copy(
        update={
            "schema_version": "committed_graph_delta_v1",
            "qualified_addressed_reports": None,
        }
    )
    payload = canonical_committed_graph_delta_bytes(legacy)
    digest = sha256(payload).hexdigest()
    assert b"qualified_addressed_reports" not in payload
    archive.put_committed_graph_delta(legacy, payload, digest)
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        (checkpoint,) = ledger.list_ingestion_paragraph_checkpoints(result.ingestion_run_id)
        with patch.object(
            ledger,
            "list_ingestion_paragraph_checkpoints",
            return_value=(replace(checkpoint, graph_delta_sha256=digest),),
        ):
            if legacy_identity_policy:
                historical = read_committed_graph_prefix(result.ingestion_run_id, ledger, archive)
                assert historical.deltas == (legacy,)
                assert (
                    historical.qualified_event_neighborhoods == live.qualified_event_neighborhoods
                )
            else:
                with pytest.raises(ValueError, match="pinned qualified role identity policy"):
                    read_committed_graph_prefix(result.ingestion_run_id, ledger, archive)
        assert archive.read_committed_graph_delta(digest) == payload
        assert read_committed_graph_prefix(result.ingestion_run_id, ledger, archive) == live
        assert not ledger.list_assertions() and not ledger.list_events()

    # A recipient is an exact optional context role, not the literal object's
    # semantic identity or an independently asserted prospective action.
    db = state / "kotekomi.db"
    with sqlite_ledger_transaction(db, create=False, immediate=True) as ledger:
        board = build_review_patch_board(repeated.ingestion_run_id, ledger, archive)
        (review_patch,) = tuple(p for p in board.patches if p.source_kind == "direct_event")
        (proof,) = review_patch.proofs
        (recipient,) = proof.object_participants
        recipient_proposal = next(m for m in board.members if m.record_id == recipient.entity_id)
        assert proof.event_attachment_proposal_id is not None
        reject_ids = (proof.event_attachment_proposal_id,)
        if legacy_identity_policy:
            reject_ids = (*reject_ids, recipient_proposal.proposal_id)
        for proposal_id in reject_ids:
            reject_proposed_change(
                ReviewProposedChangeInput(
                    proposal_id, "fixture-review", datetime.now(UTC), reason="Exclude context"
                ),
                ledger,
            )
        if prior_approval:
            approve_proposed_change(
                ReviewProposedChangeInput(
                    recipient_proposal.proposal_id, "fixture-review", datetime.now(UTC)
                ),
                ledger,
            )
        board = build_review_patch_board(repeated.ingestion_run_id, ledger, archive)
        review_patch = next(p for p in board.patches if p.source_kind == "direct_event")
        (proof,) = review_patch.proofs
        assert review_patch.status == "ready" and proof.event_attachment_proposal_id is None
        assert proof.object_participants == (() if legacy_identity_policy else (recipient,))
        assert proof.literal_object_source is not None
        assert proof.literal_object_source.exact_text == "Harbor that it might open a clinic in May"
        literal_source = proof.literal_object_source
        assert proof.subject_source is not None
        assert proof.subject_source.exact_text == "Northstar"
        subject_source = proof.subject_source
        request = ReviewPatchPlanInput(
            ingestion_run_id=repeated.ingestion_run_id,
            patch_id=review_patch.id,
            proof_proposal_id=proof.proposal_id,
            expected_revision_sha256=board.revision_sha256,
            reviewer="fixture-review",
            reviewed_at=datetime.now(UTC),
        )
        preview = plan_review_patch(
            request,
            ledger,
            archive,
            validate_event_proposal_acceptance(db, state / "archive", ledger),
        )
        assert not ledger.list_assertions()
        if prior_approval:
            (reused,) = [op for op in preview.operations if op.action == "reuse_accepted"]
            assert reused.record_id == recipient.entity_id
            assert reused.approval_provenance is not None
            # Existing approved record without exact approval provenance is
            # not a source-authorized optional connection.
            with patch.object(ledger, "list_provenance_activities_for_input", return_value=()):
                unavailable = build_review_patch_board(repeated.ingestion_run_id, ledger, archive)
            (unavailable_patch,) = [p for p in unavailable.patches if p.id == review_patch.id]
            assert not unavailable_patch.proofs[0].object_participants
            accepted_recipient = ledger.get_organization(recipient.entity_id)
            assert accepted_recipient is not None
            original_lookup = ledger.get_organization
            wrong_recipient = accepted_recipient.model_copy(update={"name": "Changed Harbor"})

            def changed_recipient(record_id: str) -> Organization | None:
                return (
                    wrong_recipient
                    if record_id == recipient.entity_id
                    else original_lookup(record_id)
                )

            with patch.object(ledger, "get_organization", side_effect=changed_recipient):
                changed = build_review_patch_board(repeated.ingestion_run_id, ledger, archive)
            (changed_patch,) = [p for p in changed.patches if p.id == review_patch.id]
            assert not changed_patch.proofs[0].object_participants
    _commit_literal_review_fixture(preview, config, db, tmp_path, capsys)
    with sqlite_ledger_transaction(db, create=False) as ledger:
        (saved,) = ledger.list_assertions()
        assert saved.relation_text == "told"
        assert saved.object_value == "Harbor that it might open a clinic in May"
        assert saved.object_entity_id is None and saved.qualified_event_id is None
        assert saved.qualifiers["modality"] == "actual"
        assert saved.object_participants == (() if legacy_identity_policy else (recipient,))
        assert saved.literal_object_source == literal_source
        assert saved.subject_source == subject_source
        subject_target = ledger.get_evidence_target(subject_source.evidence_target_id)
        assert subject_target is not None and subject_source.matches(subject_target)
        from kotekomi_application.proposed_change_review import require_assertion_evidence_target

        shifted_subject = subject_source.model_copy(
            update={
                "start_char": subject_source.start_char + 1,
                "end_char": subject_source.end_char + 1,
            }
        )
        with pytest.raises(ValueError, match="differs from its exact EvidenceTarget"):
            require_assertion_evidence_target(
                saved.model_copy(update={"subject_source": shifted_subject}), subject_target
            )
        literal_target = ledger.get_evidence_target(literal_source.evidence_target_id)
        assert literal_target is not None and literal_source.matches(literal_target)
        if legacy_identity_policy:
            assert all(row.id != recipient.entity_id for row in ledger.list_organizations())
        else:
            assert saved.object_participants[0].model_dump(mode="json")["role"] == "recipient"
            target = ledger.get_evidence_target(recipient.evidence_target_id)
            assert target is not None and recipient.matches(target)
            with pytest.raises(ValueError, match="explicit named subject and role"):
                Assertion.model_validate_json(
                    saved.model_copy(
                        update={
                            "qualifiers": {**saved.qualifiers, "recipient_id": recipient.entity_id}
                        }
                    ).model_dump_json()
                )
        assert not ledger.list_events() and not ledger.list_relationships()
        assert len(ledger.list_review_patch_decision_receipts()) == 1
        assert read_committed_graph_prefix(result.ingestion_run_id, ledger, archive) == live
        units, _, edges, _ = build_knowledge_graph_retrieval_state(ledger)
        assert len(units) == 1
        expected = {(saved.id, "assertion_subject", saved.subject_entity_id)}
        if not legacy_identity_policy:
            expected.add((saved.id, "assertion_recipient", recipient.entity_id))
        assert {(e.source_node_id, e.edge_type, e.target_node_id) for e in edges} == expected
    _assert_literal_statement_reachability(db, saved, "Northstar", capsys)
    if not swapped_roles and not legacy_identity_policy and not prior_approval:
        # The derived relationship is a test-only graph record; its source
        # evidence still belongs to the independently approved Assertion.
        import sqlite3

        from kotekomi_domain import Relationship

        assert saved.subject_entity_id is not None

        with sqlite_ledger_transaction(db, create=False) as ledger:
            ledger.save_relationship(
                Relationship(
                    id="rel_derived_report",
                    subject_id=saved.subject_entity_id,
                    predicate="communicates_with",
                    object_id=recipient.entity_id,
                    assertion_ids=(saved.id,),
                )
            )
        assert (
            cli.main(
                [
                    "retrieval",
                    "query-graph",
                    "--ledger-path",
                    str(db),
                    "--format",
                    "json",
                    "--seed",
                    "Northstar",
                    "--maximum-hops",
                    "1",
                    "--maximum-hits",
                    "5",
                    "--context-profile",
                    "retrieval-validation-v1",
                ]
            )
            == 0
        )
        output = json.loads(capsys.readouterr().out)
        by_record = {hit["source_record_id"]: hit for hit in output["hits"]}
        direct, derived = by_record[saved.id], by_record["rel_derived_report"]
        assert direct["source_evidence"] == derived["source_evidence"]
        assert derived["source_evidence"][0]["evidence_assertion_id"] == saved.id
        with sqlite3.connect(db.with_suffix(".knowledge-graph.sqlite")) as connection:
            (raw,) = connection.execute(
                "SELECT record_json FROM knowledge_graph_query_records WHERE retrieval_query_id=?",
                (output["retrieval_query_id"],),
            ).fetchone()
        assert json.loads(raw)["candidate_hits"] == [
            {key: value for key, value in hit.items() if key != "source_evidence"}
            for hit in output["hits"]
        ]

        # Direct exact record navigation returns the record itself even with a
        # zero-edge path. An entity or absent ID cannot be treated as a claim.
        from typing import Any

        def query_assertion(assertion_id: str) -> tuple[int, dict[str, Any]]:
            code = cli.main(
                [
                    "retrieval",
                    "query-graph",
                    "--ledger-path",
                    str(db),
                    "--format",
                    "json",
                    "--seed-assertion",
                    assertion_id,
                    "--maximum-hops",
                    "1",
                    "--maximum-hits",
                    "5",
                    "--context-profile",
                    "retrieval-validation-v1",
                ]
            )
            return code, json.loads(capsys.readouterr().out)

        code, exact = query_assertion(saved.id)
        assert code == 0
        exact_hits = exact["hits"]
        selected = exact_hits[0]
        assert selected["final_rank"] == 1
        assert selected["source_record_id"] == saved.id
        assert selected["traversal_path"] == {
            "node_ids": [saved.id],
            "edge_ids": [],
            "edge_directions": [],
        }
        assert selected["source_evidence"] == direct["source_evidence"]
        with sqlite3.connect(db.with_suffix(".knowledge-graph.sqlite")) as connection:
            (raw,) = connection.execute(
                "SELECT record_json FROM knowledge_graph_query_records WHERE retrieval_query_id=?",
                (exact["retrieval_query_id"],),
            ).fetchone()
        assert json.loads(raw)["seed_assertion_id"] == saved.id
        for missing in (saved.subject_entity_id, "ast_foreign"):
            code, refused = query_assertion(missing)
            assert code == 1
            assert refused["failure"] == "knowledge_graph_seed_missing"
            assert refused["hits"] == []


@pytest.mark.parametrize(("resolved", "source_only"), ((True, False), (True, True), (False, False)))
def test_ordinary_held_reference_requires_an_explicit_source_choice(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    resolved: bool,
    source_only: bool,
) -> None:
    from datetime import UTC, datetime

    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository
    from kotekomi_application.event_construction_review import EventConstructionDecisionInput
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchCommitCommandInput,
        ReviewPatchRunInput,
        ReviewPatchShowInput,
        ReviewPatchWorkspaceInput,
    )
    from kotekomi_application.graph_patch_review_commit import (
        ReviewPatchCommitInput,
        ReviewPatchDecisionReceipt,
    )
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
    from kotekomi_application.semantic_references import (
        CoreferenceExecution,
        CoreferenceInput,
        CoreferenceSpanProposal,
    )
    from kotekomi_domain import (
        Assertion,
        AssertionType,
        AttributionBasis,
        IdentityOccurrenceKind,
        SourceAuthority,
    )
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service
    from kotekomi_pipelines.hybrid_document_ingestion import (
        _FixtureCoreference,  # pyright: ignore[reportPrivateUsage]
    )

    source = "After Harbor refused the plan, the company threatened to close the center."
    rows = [
        ("After", "SCONJ", "mark", 3),
        ("Harbor", "PROPN", "nsubj", 3),
        ("refused", "VERB", "advcl", 9),
        ("the", "DET", "det", 5),
        ("plan", "NOUN", "obj", 3),
        (",", "PUNCT", "punct", 3),
        ("the", "DET", "det", 8),
        ("company", "NOUN", "nsubj", 9),
        ("threatened", "VERB", "root", 0),
        ("to", "PART", "mark", 11),
        ("close", "VERB", "xcomp", 9),
        ("the", "DET", "det", 13),
        ("center", "NOUN", "obj", 11),
        (".", "PUNCT", "punct", 9),
    ]

    analyzer = AppositionAnalyzer(
        source, rows, "threaten", verb_lemmas={"refused": "refuse", "close": "close"}
    )
    install_ingestion_fixtures(
        monkeypatch,
        analyzer=analyzer,
        event_verb=("refused", "threatened", "close"),
        subjects=("Harbor",),
    )
    _install_apposition_source(monkeypatch, source, ("Harbor", "the company"))
    previous = FixtureModelTaskRuntime.run_model_task

    def coreference(
        runtime: _FixtureCoreference, request: CoreferenceInput
    ) -> CoreferenceExecution:
        del runtime
        clusters: tuple[tuple[CoreferenceSpanProposal, ...], ...] = ()
        if request.target_text == "the company" and "Harbor" in request.source_text:
            start = request.source_text.index("Harbor")
            clusters = (
                (
                    CoreferenceSpanProposal(start, start + len("Harbor")),
                    CoreferenceSpanProposal(request.target_start, request.target_end),
                ),
            )
        return CoreferenceExecution(
            model_id="fixture-coreference",
            model_revision="1",
            resource_identity="fixture-coreference-resource",
            clusters=clusters,
            elapsed_milliseconds=0,
            raw_output=json.dumps(
                {"clusters": [[(s.start, s.end) for s in cluster] for cluster in clusters]}
            ).encode(),
        )

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if (
            task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and b"candidate_text: the company" in task.rendered_input
        ):
            return replace(
                reply,
                raw_output=(
                    b"referentiality: anaphoric\ncontextual_kind: organization\n"
                    b"discourse_role: actor\nsupport: s1\n"
                ),
            )
        if task.execution_spec.schema_id == "semantic_reference_candidate_validation_text_v1":
            prefix = b"verdict: supported" if resolved else b"verdict: unclear"
            return replace(reply, raw_output=prefix + b"\nreason: Fixture source reference.\n")
        if task.execution_spec.schema_id == "semantic_reference_challenge_text_v2":
            return replace(reply, raw_output=b"antecedent: a1\nreason: Fixture exact antecedent.\n")
        return reply

    monkeypatch.setattr(_FixtureCoreference, "propose", coreference)
    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    config = write_fixture_ingestion_config(tmp_path)
    err = StringIO()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/controller-reference",
        stdout=StringIO(),
        stderr=err,
    )
    assert result.ingestion_code == 0, err.getvalue()
    assert result.ingestion_run_id is not None
    service = create_review_patch_command_service(
        load_config(config_path=config, ledger_path_override=None, archive_path_override=None)
    )
    board = service.board(ReviewPatchRunInput(ingestion_run_id=result.ingestion_run_id))
    (held,) = tuple(
        m
        for m in board.members
        if m.record_type == "Event"
        and m.disposition == "held"
        and isinstance(record := m.proposed_body.get("record"), dict)
        and record.get("name") == "threatened"
    )
    view = service.show(
        ReviewPatchShowInput(ingestion_run_id=result.ingestion_run_id, patch_id=held.proposal_id)
    )
    choices = view.held_choices
    assert choices is not None
    assert choices.supported is resolved
    assert (choices.subject_reference_choice is not None) is resolved
    if source_only:
        from collections.abc import Iterator
        from typing import Any

        from kotekomi_application.graph_patch_review import VerifiedReviewSource
        from kotekomi_application.graph_patch_review_held import (
            VerifiedHeldEventSource,
            has_exact_held_event_source,
        )
        from kotekomi_application.held_event_construction import HeldEventChoices
        from kotekomi_application.hybrid_mention_interpretation import HybridExtractionPreview
        from kotekomi_application.ingestion_inspection import ParagraphInput
        from kotekomi_pipelines import event_review_workflow
        from kotekomi_pipelines.ingestion_token_artifact import IngestionTokenArtifact

        ledger_path = tmp_path / "state/kotekomi.db"
        before_scan = ledger_path.read_bytes()
        held_members = tuple(
            m
            for m in board.members
            if m.record_type == "Event"
            and m.disposition == "held"
            and m.review_status is ReviewStatus.PENDING
        )
        exact_members = tuple(m for m in held_members if has_exact_held_event_source(m))
        receipts = {m.source_receipt_ids[0] for m in exact_members}
        assert len(exact_members) > len(receipts) > 0
        scanned_request = ReviewPatchWorkspaceInput(
            ingestion_run_id=result.ingestion_run_id,
            patch_id=held.proposal_id,
            inspect_held_choices=True,
        )
        expected = {
            m.proposal_id: service.show(
                ReviewPatchShowInput(
                    ingestion_run_id=result.ingestion_run_id, patch_id=m.proposal_id
                )
            ).held_choices
            for m in held_members
        }
        loads: list[str] = []
        artifacts: list[str] = []
        pins: list[str] = []
        load = VerifiedHeldEventSource._load_bound_paragraph  # pyright: ignore[reportPrivateUsage]
        verify_pins = VerifiedReviewSource.verify_retained_pins

        def count_pins(self: VerifiedReviewSource) -> None:
            pins.append(self.run.id)
            verify_pins(self)

        read_artifact = event_review_workflow._read_review_artifact  # pyright: ignore[reportPrivateUsage]

        def count_load(self: VerifiedHeldEventSource, *args: Any, **kwargs: Any) -> ParagraphInput:
            loads.append(self.member.source_receipt_ids[0])
            return load(self, *args, **kwargs)

        def count_artifact(ledger_path: Path, paragraph: ParagraphInput) -> IngestionTokenArtifact:
            artifacts.append(paragraph.paragraph_node_id)
            return read_artifact(ledger_path, paragraph)

        with monkeypatch.context() as observe:
            observe.setattr(VerifiedHeldEventSource, "_load_bound_paragraph", count_load)
            observe.setattr(VerifiedReviewSource, "verify_retained_pins", count_pins)
            observe.setattr(event_review_workflow, "_read_review_artifact", count_artifact)
            normal = service.workspace(
                ReviewPatchWorkspaceInput(
                    ingestion_run_id=result.ingestion_run_id,
                    patch_id=held.proposal_id,
                )
            )
            assert "held_choice_summary" not in normal.queue.model_dump(mode="json")
            assert len(loads) == len(artifacts) == len(pins) == 1
            loads.clear()
            artifacts.clear()
            pins.clear()
            scanned = service.workspace(scanned_request)
        assert set(loads) == receipts and len(loads) == len(artifacts) == len(receipts)
        assert pins == [result.ingestion_run_id, result.ingestion_run_id]
        assert scanned.selection == normal.selection == view
        summary = scanned.queue.held_choice_summary
        assert summary is not None and summary.revision_sha256 == normal.queue.revision_sha256
        assert {item.patch_id for item in summary.items} == set(expected)
        assert len(summary.items) == len(expected)
        assert summary.checked == len(exact_members)
        assert summary.available == sum(c is not None and c.supported for c in expected.values())
        assert summary.not_checked == len(held_members) - len(exact_members)
        for item in summary.items:
            prior = expected[item.patch_id]
            assert item.status == (
                "not_checked"
                if prior is None
                else "source_choices_available"
                if prior.supported
                else "still_held"
            )
            if prior is not None:
                assert item.hold_reason == prior.hold_reason
        from kotekomi_pipelines import cli, graph_patch_review_service

        assert (
            cli.main(
                [
                    "--config",
                    str(config),
                    "review",
                    "board",
                    "--run",
                    result.ingestion_run_id,
                    "--held-choices",
                ]
            )
            == 0
        )
        cli_queue = json.loads(capsys.readouterr().out)
        assert cli_queue["held_choice_summary"] == summary.model_dump(mode="json")
        real_batch = event_review_workflow.read_held_event_choices_batch

        def incomplete(**kwargs: Any) -> Iterator[tuple[str, HeldEventChoices]]:
            yield from tuple(real_batch(**kwargs))[:-1]

        def duplicate_batch(**kwargs: Any) -> Iterator[tuple[str, HeldEventChoices]]:
            rows = tuple(real_batch(**kwargs))
            yield from (rows[0], *rows)

        for batch_fault, error in (
            (incomplete, "did not cover every exact source root"),
            (duplicate_batch, "differs from its exact source roots"),
        ):
            with monkeypatch.context() as inject:
                inject.setattr(
                    graph_patch_review_service, "read_held_event_choices_batch", batch_fault
                )
                with pytest.raises(ReviewPatchCommandError, match=error):
                    service.workspace(scanned_request)
        archive_root = ledger_path.parent / "archive"
        archive = LocalArchiveStore(archive_root)
        selected_raw: tuple[Path, bytes] | None = None

        def corrupt_selected_lower(
            self: VerifiedHeldEventSource, *args: Any, **kwargs: Any
        ) -> ParagraphInput:
            nonlocal selected_raw
            assert selected_raw is None
            validated = next(
                v
                for c, v in self.source.bindings
                if c.receipt_id == self.member.source_receipt_ids[0]
            )
            hp1 = next(
                output
                for stage, output in validated.stage_outputs.items()
                if stage.value == "hp1_mentions"
            )
            assert isinstance(hp1, HybridExtractionPreview)
            run = next(
                r
                for run_id in hp1.model_run_ids
                if (r := self.source.ledger.get_model_run(run_id)) is not None
                and r.output_digest is not None
            )
            path = archive_root / archive.ingestion_evidence_path("ModelRunOutput", run.id)
            data = path.read_bytes()
            selected_raw = (path, data)
            path.write_bytes(data + b"\n")
            return load(self, *args, **kwargs)

        try:
            with monkeypatch.context() as fault:
                fault.setattr(
                    VerifiedHeldEventSource, "_load_bound_paragraph", corrupt_selected_lower
                )
                with pytest.raises(ReviewPatchCommandError, match="Static HP1 evidence differs"):
                    service.workspace(scanned_request)
        finally:
            assert selected_raw is not None
            selected_raw[0].write_bytes(selected_raw[1])

        late_pin: tuple[Path, bytes] | None = None

        def corrupt_final_pin(**kwargs: Any) -> Iterator[tuple[str, HeldEventChoices]]:
            nonlocal late_pin
            source = kwargs["sources"][0].source
            path = archive_root / archive.ingestion_evidence_path(
                "DocumentEntityReconciliationPreview", source.retained.preview.id
            )
            data = path.read_bytes()
            count = 0
            for item in real_batch(**kwargs):
                yield item
                count += 1
                if count == len(exact_members):
                    late_pin = (path, data)
                    path.write_bytes(data + b"\n")

        try:
            with monkeypatch.context() as fault:
                fault.setattr(
                    graph_patch_review_service, "read_held_event_choices_batch", corrupt_final_pin
                )
                with pytest.raises(
                    ReviewPatchCommandError, match="does not use canonical encoding"
                ):
                    service.workspace(scanned_request)
        finally:
            assert late_pin is not None
            late_pin[0].write_bytes(late_pin[1])
        assert ledger_path.read_bytes() == before_scan
    if not resolved:
        return
    reference = choices.subject_reference_choice
    assert reference is not None and reference.evidence.identity_status == "unverified"
    assert (
        reference.evidence.antecedent.text == "Harbor"
        and reference.controller.text == "the company"
    )
    (subject,) = choices.subject_choices
    (pending,) = choices.pending_subject_identities
    assert pending.exact_text == reference.evidence.antecedent.text
    assert pending.subject_reference_choice_id == reference.choice_id
    assert pending.start < subject.start and pending.record_id.startswith("org_")
    now = datetime(2026, 12, 30, 3, 0, tzinfo=UTC)
    decision = EventConstructionDecisionInput(
        candidate_start=subject.start,
        candidate_end=subject.end,
        exact_text=subject.exact_text,
        identity_kind=IdentityOccurrenceKind.ORGANIZATION,
        identity_decision="new_identity",
        identity_name="Harbor",
        existing_identity_id=None,
        predicate="threaten",
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        reviewer="fixture",
        subject_reference_choice_id=reference.choice_id,
    )
    choice = choose_held_fixture_subject(choices, decision)
    assert choice.pending_subject_proposal_id == pending.proposal_id
    assert choice.decision.existing_identity_id == pending.record_id
    decision = choice.decision
    request = ReviewPatchPlanInput(
        ingestion_run_id=result.ingestion_run_id,
        patch_id=held.proposal_id,
        proof_proposal_id=held.proposal_id,
        expected_revision_sha256=view.revision_sha256,
        reviewer=decision.reviewer,
        reviewed_at=now,
        canonical_predicate=decision.predicate,
        held_choice=choice,
    )
    if source_only:
        payload = request.model_dump(mode="json")
        payload["held_choice"]["decision"]["source_statement_only"] = True
        request = ReviewPatchPlanInput.model_validate_json(json.dumps(payload))
        assert request.held_choice is not None
        choice, decision = request.held_choice, request.held_choice.decision
    ledger_path = tmp_path / "state/kotekomi.db"
    before = ledger_path.read_bytes()
    for invalid in (None, "0" * 64):
        changed = replace(decision, subject_reference_choice_id=invalid)
        with pytest.raises(ReviewPatchCommandError):
            service.plan_held(
                request.model_copy(
                    update={"held_choice": choice.model_copy(update={"decision": changed})}
                )
            )
        assert ledger_path.read_bytes() == before
    for wrong in (
        choice.model_copy(update={"pending_subject_proposal_id": held.proposal_id}),
        choice.model_copy(
            update={
                "decision": replace(decision, existing_identity_id="org_foreign"),
            }
        ),
    ):
        with pytest.raises(ReviewPatchCommandError, match="exact displayed source choice"):
            service.plan_held(request.model_copy(update={"held_choice": wrong}))
        assert ledger_path.read_bytes() == before
    duplicate = choice.model_copy(
        update={
            "pending_subject_proposal_id": None,
            "decision": replace(
                decision,
                identity_decision="new_identity",
                identity_name=pending.name,
                existing_identity_id=None,
            ),
        }
    )
    with pytest.raises(ReviewPatchCommandError, match="creating a duplicate"):
        service.plan_held(request.model_copy(update={"held_choice": duplicate}))
    assert ledger_path.read_bytes() == before
    plan = service.plan_held(request)
    assert plan.construction.pending_subject_acceptance is not None
    assert (
        plan.construction.identity is not None
        and plan.construction.identity.id == pending.record_id
    )
    assert plan.construction.identity_evidence is not None
    assert plan.construction.identity_evidence.exact_text == subject.exact_text
    assert plan.construction.review.reviewed_subject_reference_id == reference.choice_id
    prepared_assertion = plan.construction.prepared_assertion.accepted_record
    assert isinstance(prepared_assertion, Assertion)
    assert prepared_assertion.predicate == "threaten"
    assert prepared_assertion.object_value == "to close the center"
    assert (plan.prepared_event is None) is source_only
    if source_only:
        assert prepared_assertion.relation_text == "threatened"
        assert prepared_assertion.source_relation is not None
        assert prepared_assertion.source_relation.matches(plan.construction.statement_evidence)
        assert plan.construction.review.reviewed_source_statement_only
    assert ledger_path.read_bytes() == before
    command = ReviewPatchCommitCommandInput(
        displayed_plan=plan,
        decision=ReviewPatchCommitInput(
            patch_id=held.proposal_id,
            proof_proposal_id=held.proposal_id,
            expected_board_revision_sha256=request.expected_revision_sha256,
            expected_plan_revision_sha256=plan.revision_sha256,
            decision="approve",
        ),
    )
    save_receipt = SQLiteLedgerRepository.save_review_patch_decision_receipt

    def fail_after_reference_review(
        repository: SQLiteLedgerRepository, receipt: ReviewPatchDecisionReceipt
    ) -> None:
        save_receipt(repository, receipt)
        (review,) = repository.list_event_construction_reviews()
        assert review.reviewed_subject_reference_id == reference.choice_id
        assert repository.list_assertions() and bool(repository.list_events()) is not source_only
        assert repository.list_identity_occurrences()
        raise RuntimeError("late reference review failure")

    with monkeypatch.context() as fault:
        fault.setattr(
            SQLiteLedgerRepository,
            "save_review_patch_decision_receipt",
            fail_after_reference_review,
        )
        with pytest.raises(RuntimeError, match="late reference review failure"):
            service.commit(command)
    assert ledger_path.read_bytes() == before
    receipt = service.commit(command)
    assert service.commit(command) == receipt
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (assertion,) = ledger.list_assertions()
        events = ledger.list_events()
        (identity,) = ledger.list_organizations()
        assert assertion.subject_entity_id == identity.id == pending.record_id
        assert assertion.predicate == "threaten"
        assert (
            assertion.object_value == "to close the center"
            and assertion.qualifiers["modality"] == "actual"
        )
        if source_only:
            assert not events and assertion.source_relation is not None
            assert assertion.relation_text == "threatened"
            current = ledger.get_proposed_change(held.proposal_id)
            assert current is not None and current.review_status is ReviewStatus.PENDING
        else:
            (event,) = events
            assert event.participant_organization_ids == (identity.id,)
        assert len(ledger.list_identity_occurrences()) == 1 and len(receipt.results) == (
            (4 if choice.pending_subject_proposal_id else 3) - int(source_only)
        )
    if source_only:
        _assert_literal_statement_reachability(ledger_path, assertion, identity.name, capsys)
        import shutil
        import sqlite3

        assertion_proposal_id = receipt.results[-1].proposal_id
        archive_path = ledger_path.parent / "archive"
        validate_event_proposals_acceptance(ledger_path, archive_path, (assertion_proposal_id,))
        for mode in (
            "strip_relation",
            "strip_both",
            "strip_all",
            "missing_identity_proof",
            "changed_identity_decision",
            "foreign_identity_node",
            "foreign_result",
            "foreign_label",
            "foreign_predicate",
        ):
            corrupted = tmp_path / mode
            shutil.copytree(ledger_path.parent, corrupted)
            corrupted_db = corrupted / ledger_path.name
            with sqlite_ledger_transaction(corrupted_db, create=False) as ledger:
                proposal = ledger.get_proposed_change(assertion_proposal_id)
                assert proposal is not None
                payload = proposal.model_dump(mode="json")
                (review,) = ledger.list_event_construction_reviews()
                identity = ledger.get_proposed_change("pcg_" + review.decision_sha256[:24])
                assert identity is not None
            with sqlite3.connect(corrupted_db) as connection:
                if mode in {
                    "missing_identity_proof",
                    "changed_identity_decision",
                    "foreign_identity_node",
                }:
                    if mode == "missing_identity_proof":
                        assert (
                            connection.execute(
                                "DELETE FROM proposed_changes WHERE id = ?", (identity.id,)
                            ).rowcount
                            == 1
                        )
                    else:
                        changed = identity.model_dump(mode="json")
                        if mode == "changed_identity_decision":
                            changed["proposed_json"]["identity_name"] = "Invented identity"
                        else:
                            changed["proposed_json"]["occurrence"]["node_id"] = "nod_foreign"
                        assert (
                            connection.execute(
                                "UPDATE proposed_changes SET payload_json = ? WHERE id = ?",
                                (json.dumps(changed), identity.id),
                            ).rowcount
                            == 1
                        )
                elif mode != "foreign_result":
                    if mode in {"strip_relation", "strip_both", "strip_all"}:
                        payload["accepted_json"].pop("source_relation")
                    elif mode == "foreign_label":
                        payload["accepted_json"]["relation_label"] = "invented"
                    elif mode == "foreign_predicate":
                        payload["accepted_json"]["predicate"] = "invented"
                    assert (
                        connection.execute(
                            "UPDATE proposed_changes SET payload_json = ? WHERE id = ?",
                            (json.dumps(payload), assertion_proposal_id),
                        ).rowcount
                        == 1
                    )
                if mode in {"strip_both", "strip_all"}:
                    assert (
                        connection.execute(
                            "DELETE FROM review_patch_decision_receipts WHERE id = ?", (receipt.id,)
                        ).rowcount
                        == 1
                    )
                    if mode == "strip_all":
                        stripped = review.model_dump(mode="json")
                        stripped.pop("reviewed_source_statement_only")
                        assert (
                            connection.execute(
                                "UPDATE event_construction_reviews "
                                "SET payload_json = ? WHERE id = ?",
                                (json.dumps(stripped), review.id),
                            ).rowcount
                            == 1
                        )
                elif mode == "foreign_result":
                    altered = receipt.model_dump(mode="json")
                    altered["results"][-1]["record_id"] = "ast_foreign"
                    altered["receipt_sha256"] = ""
                    rehashed = ReviewPatchDecisionReceipt.model_validate_json(json.dumps(altered))
                    assert (
                        connection.execute(
                            "UPDATE review_patch_decision_receipts "
                            "SET payload_json = ? WHERE id = ?",
                            (rehashed.model_dump_json(), receipt.id),
                        ).rowcount
                        == 1
                    )
            with pytest.raises(
                ValueError,
                match=(
                    "source roles differ"
                    if mode == "strip_relation"
                    else "Accepted literal differs"
                    if mode in {"foreign_label", "foreign_predicate"}
                    else "decision binding"
                    if mode
                    in {
                        "strip_all",
                        "missing_identity_proof",
                        "changed_identity_decision",
                        "foreign_identity_node",
                    }
                    else "human decision receipt"
                ),
            ):
                validate_event_proposals_acceptance(
                    corrupted_db, corrupted / "archive", (assertion_proposal_id,)
                )


def seed_reporting_origin_review_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    literal: bool = True,
    discourse_role: str = "origin",
) -> tuple[Path, str, str]:
    """Seed one ordinary source/receipt review, shared by the browser journey."""
    from kotekomi_application.graph_patch_review_commands import ReviewPatchRunInput
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    subject = "officials" if literal else "Northstar"
    source = f"According to Gazette, {subject} adopted a policy."
    rows = [
        ("According", "ADP", "case", 3),
        ("to", "ADP", "fixed", 1),
        ("Gazette", "PROPN", "obl", 6),
        (",", "PUNCT", "punct", 3),
        (subject, "NOUN" if literal else "PROPN", "nsubj", 6),
        ("adopted", "VERB", "root", 0),
        ("a", "DET", "det", 8),
        ("policy", "NOUN", "obj", 6),
        (".", "PUNCT", "punct", 6),
    ]
    names = ("Gazette",) if literal else ("Gazette", "Northstar")
    analyzer = AppositionAnalyzer(source, rows, "adopt")
    install_ingestion_fixtures(monkeypatch, analyzer=analyzer, event_verb="adopted", subjects=names)
    _install_apposition_source(monkeypatch, source, names)
    original = FixtureModelTaskRuntime.run_model_task

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = original(runtime, task)
        if task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3" and (
            b"candidate_text: Gazette" in task.rendered_input
        ):
            return replace(
                reply,
                raw_output=(
                    "referentiality: specific_entity\ncontextual_kind: organization\n"
                    f"discourse_role: {discourse_role}\nsupport: s1\n"
                ).encode(),
            )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    if literal:
        from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval

        from packages.pipelines.tests.support.operator_journey_fixtures import (
            install_predicate_argument_fixture,
        )

        def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
            if window != tuple(row[0] for row in rows):
                return ()
            return (
                tuple(
                    PredicateRoleInterval(label=label, start=start, end=end)
                    for label, start, end in (
                        ("ARGM-ADV", 0, 3),
                        ("ARG0", 4, 5),
                        ("PRED", 5, 6),
                        ("ARG1", 6, 8),
                    )
                ),
            )

        config = install_predicate_argument_fixture(monkeypatch, tmp_path, frames).config_on()
    else:
        config = write_fixture_ingestion_config(tmp_path)
    err = StringIO()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/held-origin",
        stdout=StringIO(),
        stderr=err,
    )
    assert result.ingestion_code == 0, err.getvalue()
    assert result.ingestion_run_id is not None
    service = create_review_patch_command_service(
        load_config(config_path=config, ledger_path_override=None, archive_path_override=None)
    )
    board = service.board(ReviewPatchRunInput(ingestion_run_id=result.ingestion_run_id))
    (member,) = tuple(
        m for m in board.members if m.record_type == "Event" and m.disposition == "held"
    )
    return config, result.ingestion_run_id, member.proposal_id


@pytest.mark.parametrize(
    "origin_role",
    (
        "origin",
        "actor",
        "literal_origin",
        "literal_actor",
        "literal_origin_reuse",
        "literal_origin_rejected",
        "literal_origin_patch_reject",
    ),
)
def test_ordinary_held_reporting_origin_requires_exact_source_review(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    origin_role: str,
) -> None:
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchShowInput,
    )
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.event_review_workflow import build_event_review_packet
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    literal = origin_role.startswith("literal_")
    discourse_role = (
        origin_role.removeprefix("literal_")
        .removesuffix("_reuse")
        .removesuffix("_rejected")
        .removesuffix("_patch_reject")
    )
    literal_origin = literal and discourse_role == "origin"
    subject = "officials" if literal else "Northstar"
    source = f"According to Gazette, {subject} adopted a policy."
    config, run_id, patch_id = seed_reporting_origin_review_fixture(
        tmp_path, monkeypatch, literal=literal, discourse_role=discourse_role
    )
    db = tmp_path / "state" / "kotekomi.db"
    archive = db.parent / "archive"
    service = create_review_patch_command_service(
        load_config(config_path=config, ledger_path_override=None, archive_path_override=None)
    )
    before = db.read_bytes()
    view = service.show(ReviewPatchShowInput(ingestion_run_id=run_id, patch_id=patch_id))
    choices = view.held_choices
    assert choices is not None and choices.supported is literal_origin
    if not choices.supported:
        assert (
            choices.hold_reason
            == "Independent source scope or reporting attribution is unresolved."
        )
    packet = build_event_review_packet(
        ledger_path=db,
        archive_path=archive,
        ingestion_run_id=run_id,
        event_id=choices.event_id,
    )
    assert choices.reporting_origin_evidence == packet.reporting_origin_evidence
    origin = choices.reporting_origin_evidence
    if discourse_role == "origin":
        assert origin is not None and origin.identity_status == "unverified"
        assert origin.origin.text == "Gazette"
        assert origin.carrier.text == "According to Gazette"
        assert origin.governed_clause.text == f"{subject} adopted a policy."
        assert origin.support_evidence_target_id
        assert origin.mention_candidate_id and origin.mention_interpretation_id
        if literal:
            native = choices.native_literal_choice
            assert native is not None and native.option.subject_name is None
            assert native.option.subject.text == subject
            assert native.option.object.text == "a policy"
            assert native.option.statement.text == source[:-1]
            assert native.option.reporting_origin_identity is not None
            assert native.option.reporting_origin_identity.exact_text == "Gazette"
            assert not native.participants
        else:
            assert choices.native_literal_choice is None
    else:
        assert origin is None
        assert "reporting_origin_evidence" not in choices.model_dump(mode="json")
        assert choices.native_literal_choice is None
    assert db.read_bytes() == before
    with sqlite_ledger_transaction(db, create=False) as ledger:
        assert not ledger.list_assertions() and not ledger.list_organizations()
        assert not ledger.list_review_patch_decision_receipts()
    if not literal_origin:
        return
    from datetime import UTC, datetime

    from kotekomi_application.event_construction_review import EventConstructionDecisionInput
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchCommitCommandInput,
    )
    from kotekomi_application.graph_patch_review_commit import (
        ReviewPatchCommitInput,
        ReviewPatchDecisionReceipt,
    )
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
    from kotekomi_application.held_event_construction import HeldEventChoice
    from kotekomi_domain import (
        AssertionType,
        AttributionBasis,
        EpistemicScope,
        Organization,
        SourceAuthority,
    )

    native = choices.native_literal_choice
    assert native is not None and native.option.reporting_origin_identity is not None
    publisher = native.option.reporting_origin_identity
    reuse = origin_role.endswith("_reuse")
    rejected = origin_role.endswith("_rejected")
    if reuse or rejected:
        from kotekomi_application.proposed_change_review import (
            ReviewProposedChangeInput,
            approve_proposed_change,
            reject_proposed_change,
        )

        with sqlite_ledger_transaction(db, create=False) as ledger:
            prior = ReviewProposedChangeInput(
                publisher.proposal_id, "prior reviewer", datetime.now(UTC)
            )
            if rejected:
                reject_proposed_change(prior, ledger)
            else:
                approve_proposed_change(prior, ledger)
        view = service.show(ReviewPatchShowInput(ingestion_run_id=run_id, patch_id=patch_id))
        choices = view.held_choices
        assert choices is not None and choices.native_literal_choice is not None
        native = choices.native_literal_choice
        assert native.option.reporting_origin_identity == publisher
        assert native.reporting_origin_disposition == ("held" if rejected else "accepted")
        assert choices.supported is not rejected
        if rejected:
            return
        before = db.read_bytes()
    decision = EventConstructionDecisionInput(
        candidate_start=native.option.subject.start,
        candidate_end=native.option.subject.end,
        exact_text=native.option.subject.text,
        identity_kind=None,
        identity_decision="literal_source",
        identity_name=None,
        existing_identity_id=None,
        predicate="adopt",
        assertion_type=AssertionType.SOURCE_CLAIM,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.REPORTED_BY_SOURCE,
        reviewer="fixture",
        native_literal_choice_id=native.choice_id,
        reporting_origin_identity=publisher,
    )
    request = ReviewPatchPlanInput(
        ingestion_run_id=run_id,
        patch_id=patch_id,
        proof_proposal_id=patch_id,
        expected_revision_sha256=view.revision_sha256,
        reviewer="fixture",
        reviewed_at=datetime.now(UTC),
        canonical_predicate="adopt",
        held_choice=HeldEventChoice(packet_sha256=choices.packet_sha256, decision=decision),
    )
    for forged in (
        replace(decision, reporting_origin_identity=None),
        replace(
            decision,
            reporting_origin_identity=publisher.model_copy(update={"record_id": "org_foreign"}),
        ),
        replace(decision, attribution_basis=AttributionBasis.DIRECT_DOCUMENT),
    ):
        with pytest.raises(ReviewPatchCommandError):
            service.plan_held(
                request.model_copy(
                    update={
                        "held_choice": HeldEventChoice(
                            packet_sha256=choices.packet_sha256, decision=forged
                        )
                    }
                )
            )
        assert db.read_bytes() == before
    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

    if not reuse:
        save_org = SQLiteLedgerRepository.save_organization

        def drift_publisher(repository: SQLiteLedgerRepository, record: Organization) -> None:
            save_org(repository, record.model_copy(update={"name": "Invented outlet"}))

        with monkeypatch.context() as fault:
            fault.setattr(SQLiteLedgerRepository, "save_organization", drift_publisher)
            with pytest.raises(ReviewPatchCommandError, match="original typed record"):
                service.plan_held(request)
        assert db.read_bytes() == before

    plan = service.plan_held(request)
    assert plan.prepared_event is None
    assert plan.construction.reporting_origin_operation is not None
    assert plan.construction.reporting_origin_operation.identity == publisher
    assert (plan.construction.reporting_origin_operation.prepared_acceptance is None) is reuse
    assertion = plan.construction.prepared_assertion.accepted_record
    assert isinstance(assertion, Assertion)
    assert assertion.subject_entity_id is None and assertion.subject_value == subject
    assert assertion.object_value == "a policy"
    assert assertion.attributed_to_id == publisher.record_id
    assert assertion.epistemic_scope is EpistemicScope.ATTRIBUTED_STATEMENT
    assert assertion.attribution_basis is AttributionBasis.REPORTED_BY_SOURCE
    assert assertion.source_authority is SourceAuthority.SECONDARY
    assert (
        assertion.source_relation is not None and assertion.source_relation.exact_text == "adopted"
    )
    assert assertion.subject_source is not None and assertion.subject_source.exact_text == subject
    assert (
        assertion.literal_object_source is not None
        and assertion.literal_object_source.exact_text == "a policy"
    )
    assert "According to Gazette" in plan.construction.statement_evidence.exact_text
    assert db.read_bytes() == before
    command = ReviewPatchCommitCommandInput(
        displayed_plan=plan,
        decision=ReviewPatchCommitInput(
            patch_id=request.patch_id,
            proof_proposal_id=request.proof_proposal_id,
            expected_board_revision_sha256=request.expected_revision_sha256,
            expected_plan_revision_sha256=plan.revision_sha256,
            decision="approve",
        ),
    )
    if origin_role.endswith("_patch_reject"):
        rejected = service.commit(
            command.model_copy(
                update={
                    "decision": command.decision.model_copy(
                        update={
                            "decision": "reject",
                            "reason": "Explicit controlled source rejection",
                        }
                    )
                }
            )
        )
        assert len(rejected.results) == 1 and rejected.results[0].disposition == "rejected"
        with sqlite_ledger_transaction(db, create=False) as ledger:
            assert not ledger.list_organizations() and not ledger.list_assertions()
            assert not ledger.list_event_construction_reviews()
            assert ledger.list_review_patch_decision_receipts() == (rejected,)
        return
    if not reuse:
        save_receipt = SQLiteLedgerRepository.save_review_patch_decision_receipt

        def fail_after_attribution(
            repository: SQLiteLedgerRepository, receipt: ReviewPatchDecisionReceipt
        ) -> None:
            save_receipt(repository, receipt)
            assert len(repository.list_organizations()) == len(repository.list_assertions()) == 1
            assert not repository.list_events()
            raise RuntimeError("late reporting approval failure")

        with monkeypatch.context() as fault:
            fault.setattr(
                SQLiteLedgerRepository, "save_review_patch_decision_receipt", fail_after_attribution
            )
            with pytest.raises(RuntimeError, match="late reporting approval"):
                service.commit(command)
        assert db.read_bytes() == before
    receipt = service.commit(command)
    assert service.commit(command) == receipt
    assert tuple(r.record_type for r in receipt.results) == ("Organization", "Assertion")
    assert receipt.results[0].record_id == publisher.record_id
    assert receipt.results[0].disposition == ("reused_accepted" if reuse else "approved")
    assert (
        receipt.results[0].review_provenance_id
        == plan.construction.reporting_origin_operation.approval_provenance.id
    )
    with sqlite_ledger_transaction(db, create=False) as ledger:
        (saved,) = ledger.list_assertions()
        assert saved == assertion
        (organization,) = ledger.list_organizations()
        assert organization.id == publisher.record_id
        assert (
            not ledger.list_events()
            and not ledger.list_actors()
            and not ledger.list_relationships()
        )
        assert not ledger.list_identity_occurrences()
        assert len(ledger.list_review_patch_decision_receipts()) == 1
    validate_event_proposals_acceptance(db, archive, (receipt.results[-1].proposal_id,))
    after = service.show(ReviewPatchShowInput(ingestion_run_id=run_id, patch_id=patch_id))
    assert after.held_choices is not None and not after.held_choices.supported
    assert after.held_choices.native_literal_choice is None
    assert after.held_choices.reviewed_reporting_origin == publisher
    # A display-only review ID is not reporting authority. The build path may
    # reconstruct an unresolved origin for cold replay only with the exact saved
    # review that independently binds the same source, origin and decision.
    from kotekomi_application.event_construction_review import (
        EventConstructionReviewError,
        validate_packet_bindings,
    )

    rebound = build_event_review_packet(
        ledger_path=db,
        archive_path=archive,
        ingestion_run_id=run_id,
        event_id=choices.event_id,
    )
    with sqlite_ledger_transaction(db, create=False) as ledger:
        (saved_review,) = ledger.list_event_construction_reviews()
    assert rebound.existing_review_id == saved_review.id
    assert rebound.reporting_origin_evidence == origin
    validate_packet_bindings(rebound, existing_review=saved_review)
    with pytest.raises(EventConstructionReviewError, match="Reporting origin evidence"):
        validate_packet_bindings(rebound)
    for invalid in (
        saved_review.model_copy(update={"ingestion_run_id": "igr_foreign"}),
        saved_review.model_copy(update={"source_text_sha256": "0" * 64}),
        saved_review.model_copy(update={"reviewed_reporting_origin": None}),
    ):
        with pytest.raises(EventConstructionReviewError, match="Reporting origin evidence"):
            validate_packet_bindings(rebound, existing_review=invalid)
    incomplete = replace(
        rebound,
        native_literal_option=native.option.model_copy(update={"reporting_origin_identity": None}),
    )
    with pytest.raises(EventConstructionReviewError, match="Reporting origin evidence"):
        validate_packet_bindings(incomplete, existing_review=saved_review)
    if reuse:
        return
    import shutil
    import sqlite3

    # The decision receipt must certify exactly the approved publisher authority,
    # not merely a current record or an attacker-rehashed receipt.
    for mode in ("foreign_provenance", "strip_origin", "changed_publisher"):
        corrupt = tmp_path / mode
        shutil.copytree(db.parent, corrupt)
        corrupt_db = corrupt / db.name
        with sqlite3.connect(corrupt_db) as connection:
            if mode == "foreign_provenance":
                raw = receipt.model_dump(mode="json")
                raw["results"][0]["review_provenance_id"] = "prv_foreign"
                raw["receipt_sha256"] = ""
                forged_receipt = ReviewPatchDecisionReceipt.model_validate_json(json.dumps(raw))
                connection.execute(
                    "update review_patch_decision_receipts set payload_json=? where id=?",
                    (forged_receipt.model_dump_json(), receipt.id),
                )
            elif mode == "changed_publisher":
                body = organization.model_copy(update={"name": "Invented outlet"})
                connection.execute(
                    "update organizations set payload_json=? where id=?",
                    (body.model_dump_json(), organization.id),
                )
            else:
                review = plan.construction.review
                raw = review.model_dump(mode="json")
                raw.pop("reviewed_reporting_origin")
                raw["attribution_basis"] = "direct_document"
                raw["assertion_type"] = "reported_observation"
                connection.execute(
                    "update event_construction_reviews set payload_json=? where id=?",
                    (json.dumps(raw), review.id),
                )
                connection.execute(
                    "delete from review_patch_decision_receipts where id=?", (receipt.id,)
                )
        with pytest.raises(ValueError):
            validate_event_proposals_acceptance(
                corrupt_db, corrupt / "archive", (receipt.results[-1].proposal_id,)
            )


@pytest.mark.parametrize(
    "participant_mode",
    (
        "none",
        "both",
        "one_rejected",
        "one_approved",
        "reject_patch",
        "native_required",
        "native_unrelated_tail",
        "native_report",
        "native_report_embedded_time",
        "native_report_detached",
        "native_report_partial_object",
        "native_manner",
        "native_manner_detached",
        "native_action_embedded",
        "native_action_outer",
        "native_action_detached",
        "native_action_omitted",
        "native_action_negated",
        "native_action_hypothetical",
    ),
)
def test_ordinary_held_native_source_choice_is_one_exact_human_statement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    participant_mode: str,
) -> None:
    from datetime import UTC, datetime

    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository
    from kotekomi_application.event_construction_review import EventConstructionDecisionInput
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchCommitCommandInput,
        ReviewPatchRunInput,
        ReviewPatchShowInput,
    )
    from kotekomi_application.graph_patch_review_commit import (
        ReviewPatchCommitInput,
        ReviewPatchDecisionReceipt,
    )
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_application.proposed_change_review import (
        ReviewProposedChangeInput,
        approve_proposed_change,
        reject_proposed_change,
    )
    from kotekomi_domain import (
        AssertionType,
        AttributionBasis,
        IdentityOccurrenceKind,
        SourceAuthority,
    )
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    native_report = participant_mode.startswith("native_report")
    native_manner = participant_mode.startswith("native_manner")
    native_action = participant_mode.startswith("native_action")
    unsupported_native = participant_mode in {
        "native_unrelated_tail",
        "native_report_embedded_time",
        "native_report_detached",
        "native_report_partial_object",
        "native_manner_detached",
        "native_action_detached",
        "native_action_omitted",
        "native_action_negated",
        "native_action_hypothetical",
    }
    native_required = (
        native_action
        or native_manner
        or native_report
        or participant_mode
        in {
            "native_required",
            "native_unrelated_tail",
        }
    )
    if native_action:
        outer = participant_mode == "native_action_outer"
        negated = participant_mode == "native_action_negated"
        hypothetical = participant_mode == "native_action_hypothetical"
        prefix = "did not " if negated else "might " if hypothetical else ""
        verb = "begin" if prefix else "began"
        source = (
            f"In May 2025, Northstar {verb} adopting a policy."
            if outer
            else f"Northstar {prefix}{verb} adopting a policy in May 2025."
        )
        subject = 5 if outer else 1
        head = subject + (3 if negated else 2 if hypothetical else 1)
        rows: list[tuple[str, str, str, int]] = []
        if outer:
            rows += [
                ("In", "ADP", "case", 2),
                ("May", "PROPN", "obl", head),
                ("2025", "NUM", "nmod:unmarked", 2),
                (",", "PUNCT", "punct", 2),
            ]
        rows += [("Northstar", "PROPN", "nsubj", head)]
        if negated:
            rows += [("did", "AUX", "aux", head), ("not", "PART", "advmod", head)]
        elif hypothetical:
            rows += [("might", "AUX", "aux", head)]
        rows += [
            (verb, "VERB", "root", 0),
            (
                "adopting",
                "VERB",
                "parataxis" if participant_mode == "native_action_detached" else "xcomp",
                head,
            ),
            ("a", "DET", "det", head + 3),
            ("policy", "NOUN", "obj", head + 1),
        ]
        if not outer:
            rows += [
                ("in", "ADP", "case", head + 5),
                ("May", "PROPN", "obl", head + 1),
                ("2025", "NUM", "nmod:unmarked", head + 5),
            ]
        rows += [(".", "PUNCT", "punct", head)]
        role_intervals = (
            ("ARG0", subject - 1, subject),
            ("PRED", head - 1, head),
            ("ARG1", head, head + (1 if participant_mode == "native_action_omitted" else 3)),
            ("ARGM-TMP", 0, 3) if outer else ("ARGM-TMP", head + 3, head + 6),
        )
        if negated:
            role_intervals += (("ARGM-NEG", 2, 3),)
        elif hypothetical:
            role_intervals += (("ARGM-MOD", 1, 2),)
        expected_time = "In May 2025" if outer else None
        expected_object = "adopting a policy" if outer else "adopting a policy in May 2025"
        names = ("Northstar",)
        analyzer = AppositionAnalyzer(source, rows, "begin", verb_lemmas={"adopting": "adopt"})
        expected_expression = verb
    elif native_manner:
        source = "In May 2025, Northstar publicly adopted a policy for regional clinics."
        rows = [
            ("In", "ADP", "case", 2),
            ("May", "PROPN", "obl", 7),
            ("2025", "NUM", "nmod:unmarked", 2),
            (",", "PUNCT", "punct", 2),
            ("Northstar", "PROPN", "nsubj", 7),
            ("publicly", "ADV", "advmod", 5 if participant_mode == "native_manner_detached" else 7),
            ("adopted", "VERB", "root", 0),
            ("a", "DET", "det", 9),
            ("policy", "NOUN", "obj", 7),
            ("for", "ADP", "case", 12),
            ("regional", "ADJ", "amod", 12),
            ("clinics", "NOUN", "nmod", 9),
            (".", "PUNCT", "punct", 7),
        ]
        names = ("Northstar",)
        verb = "adopted"
        analyzer = AppositionAnalyzer(source, rows, "adopt")
        role_intervals = (
            ("ARGM-TMP", 0, 3),
            ("ARG0", 4, 5),
            ("ARGM-MNR", 5, 6),
            ("PRED", 6, 7),
            ("ARG1", 7, 12),
        )
        expected_expression = "adopted"
        expected_object = "a policy for regional clinics"
        expected_time = "In May 2025"
    elif native_report:
        source = "That month, Northstar reported that Cedar had funded clinics."
        rows = [
            ("That", "DET", "det", 2),
            (
                "month",
                "NOUN",
                "obl:unmarked",
                9 if participant_mode == "native_report_embedded_time" else 5,
            ),
            (",", "PUNCT", "punct", 2),
            ("Northstar", "PROPN", "nsubj", 5),
            ("reported", "VERB", "root", 0),
            ("that", "SCONJ", "mark", 9),
            ("Cedar", "PROPN", "nsubj", 9),
            ("had", "AUX", "aux", 9),
            (
                "funded",
                "VERB",
                "parataxis" if participant_mode == "native_report_detached" else "ccomp",
                5,
            ),
            ("clinics", "NOUN", "obj", 9),
            (".", "PUNCT", "punct", 5),
        ]
        names = ("Northstar", "Cedar")
        verb = "reported"
        analyzer = AppositionAnalyzer(
            source, rows, "report", verb_lemmas={"funded": "fund", "had": "have"}
        )
        role_intervals = (
            ("ARGM-TMP", 0, 2),
            ("ARG0", 3, 4),
            ("PRED", 4, 5),
            ("ARG1", 5, 9 if participant_mode == "native_report_partial_object" else 10),
        )
        expected_expression = "reported"
        expected_object = "that Cedar had funded clinics"
        expected_time = "That month"
    elif native_required:
        unrelated_tail = participant_mode == "native_unrelated_tail"
        source = "In May 2025, Northstar adopted a policy" + (
            " and Harbor funded clinics." if unrelated_tail else " for regional clinics."
        )
        rows = [
            ("In", "ADP", "case", 2),
            ("May", "PROPN", "obl", 6),
            ("2025", "NUM", "nmod:unmarked", 2),
            (",", "PUNCT", "punct", 2),
            ("Northstar", "PROPN", "nsubj", 6),
            ("adopted", "VERB", "root", 0),
            ("a", "DET", "det", 8),
            ("policy", "NOUN", "obj", 6),
        ]
        if unrelated_tail:
            rows += [
                ("and", "CCONJ", "cc", 11),
                ("Harbor", "PROPN", "nsubj", 11),
                ("funded", "VERB", "conj", 6),
                ("clinics", "NOUN", "obj", 11),
                (".", "PUNCT", "punct", 6),
            ]
        else:
            rows += [
                ("for", "ADP", "case", 11),
                ("regional", "ADJ", "amod", 11),
                ("clinics", "NOUN", "nmod", 8),
                (".", "PUNCT", "punct", 6),
            ]
        names = ("Northstar", "Harbor") if unrelated_tail else ("Northstar",)
        verb = "adopted"
        analyzer = AppositionAnalyzer(source, rows, "adopt", verb_lemmas={"funded": "fund"})
        role_intervals = (
            ("ARGM-TMP", 0, 3),
            ("ARG0", 4, 5),
            ("PRED", 5, 6),
            ("ARG1", 6, 8),
        )
        expected_expression = "adopted"
        expected_object = "a policy for regional clinics"
        expected_time = "In May 2025"
    else:
        source = (
            "By March 2025, Northstar had already partnered with Atlas and Harbor, "
            "organizations that funded Cedar."
        )
        rows = [
            ("By", "ADP", "case", 2),
            ("March", "PROPN", "obl", 8),
            ("2025", "NUM", "nmod:unmarked", 2),
            (",", "PUNCT", "punct", 2),
            ("Northstar", "PROPN", "nsubj", 8),
            ("had", "AUX", "aux", 8),
            ("already", "ADV", "advmod", 8),
            ("partnered", "VERB", "root", 0),
            ("with", "ADP", "case", 10),
            ("Atlas", "PROPN", "obl", 8),
            ("and", "CCONJ", "cc", 12),
            ("Harbor", "PROPN", "conj", 10),
            (",", "PUNCT", "punct", 14),
            ("organizations", "NOUN", "conj", 10),
            ("that", "PRON", "nsubj", 16),
            ("funded", "VERB", "acl:relcl", 14),
            ("Cedar", "PROPN", "obj", 16),
            (".", "PUNCT", "punct", 8),
        ]
        names = ("Northstar", "Atlas", "Harbor", "Cedar")
        analyzer = AppositionAnalyzer(
            source, rows, "partner", verb_lemmas={"funded": "fund", "had": "have"}
        )
        verb = "partnered"
        role_intervals = (
            ("ARGM-TMP", 0, 3),
            ("ARG0", 4, 5),
            ("ARGM-TMP", 6, 7),
            ("PRED", 7, 8),
            ("ARG1", 8, 17),
        )
        expected_expression = "had already partnered"
        expected_object = "with Atlas and Harbor, organizations that funded Cedar"
        expected_time = "By March 2025"
    install_ingestion_fixtures(
        monkeypatch, analyzer=analyzer, event_verb=(verb, "funded"), subjects=names
    )
    _install_apposition_source(monkeypatch, source, names)
    previous = FixtureModelTaskRuntime.run_model_task

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if task.task_type == "hybrid_event_presentation":
            return replace(
                reply,
                raw_output=(
                    b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
                    b"reason: Fixture source.\n"
                ),
            )
        if task.task_type == "hybrid_semantic_source_support":
            return replace(reply, raw_output=b"outcome: ambiguous\nreason: Fixture held.")
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        if verb not in window:
            return ()
        assert window == tuple(word for word, *_ in rows)
        return (
            tuple(
                PredicateRoleInterval(label=label, start=start, end=end)
                for label, start, end in role_intervals
            ),
        )

    fixture = install_predicate_argument_fixture(monkeypatch, tmp_path, frames)
    config = fixture.config_on()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/native-human-held",
        stdout=StringIO(),
        stderr=StringIO(),
    )
    assert result.ingestion_code == 0 and result.ingestion_run_id is not None
    db = tmp_path / "state" / "kotekomi.db"
    archive_path = db.parent / "archive"
    service = create_review_patch_command_service(
        load_config(config_path=config, ledger_path_override=None, archive_path_override=None)
    )
    board = service.board(ReviewPatchRunInput(ingestion_run_id=result.ingestion_run_id))
    (member,) = tuple(
        member
        for member in board.members
        if member.record_type == "Event"
        and member.disposition == "held"
        and isinstance(body := member.proposed_body.get("record"), dict)
        and body.get("name") == verb
    )
    view = service.show(
        ReviewPatchShowInput(ingestion_run_id=result.ingestion_run_id, patch_id=member.proposal_id)
    )
    choices = view.held_choices
    assert choices is not None
    if unsupported_native:
        assert choices.native_literal_choice is None
        return
    assert choices.supported, (
        choices.hold_reason,
        choices.source_subject,
        choices.source_object,
        choices.subject_choices,
    )
    native = choices.native_literal_choice
    assert native is not None
    assert native.option.predicate_expression.text == expected_expression
    assert native.option.object.text == expected_object
    if expected_time is None:
        assert native.option.time is None
    else:
        assert native.option.time is not None and native.option.time.text == expected_time
    if native_manner:
        assert native.option.manner is not None and native.option.manner.text == "publicly"
    else:
        assert native.option.manner is None
    if native_required:
        assert native.option.native_inventory_required and not native.participants
    else:
        assert tuple(offer.identity.exact_text for offer in native.participants) == (
            "Atlas",
            "Harbor",
        )
    assert all(offer.disposition == "pending" for offer in native.participants)
    if participant_mode in {"one_rejected", "one_approved"}:
        harbor = native.participants[1].identity
        with sqlite_ledger_transaction(db, create=False, immediate=True) as ledger:
            prior = ReviewProposedChangeInput(
                harbor.proposal_id,
                "prior-human",
                datetime.now(UTC),
                reason="Prior independent identity review",
                validate_acceptance=validate_event_proposal_acceptance(db, archive_path, ledger),
            )
            if participant_mode == "one_rejected":
                reject_proposed_change(prior, ledger)
            else:
                approve_proposed_change(prior, ledger)
        view = service.show(
            ReviewPatchShowInput(
                ingestion_run_id=result.ingestion_run_id, patch_id=member.proposal_id
            )
        )
        choices = view.held_choices
        assert choices is not None and choices.native_literal_choice is not None
        native = choices.native_literal_choice
        assert native.participants[1].disposition == (
            "held" if participant_mode == "one_rejected" else "accepted"
        )
    selected_participants = (
        tuple(offer.identity for offer in native.participants if offer.disposition != "held")
        if participant_mode != "none"
        else ()
    )
    (subject,) = choices.subject_choices
    decision = EventConstructionDecisionInput(
        candidate_start=subject.start,
        candidate_end=subject.end,
        exact_text=subject.exact_text,
        identity_kind=IdentityOccurrenceKind.ORGANIZATION,
        identity_decision="new_identity",
        identity_name="Northstar",
        existing_identity_id=None,
        predicate=verb,
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        reviewer="fixture",
        native_literal_choice_id=native.choice_id,
        native_literal_participants=selected_participants,
    )
    choice = choose_held_fixture_subject(choices, decision)
    now = datetime.now(UTC)
    request = ReviewPatchPlanInput(
        ingestion_run_id=result.ingestion_run_id,
        patch_id=member.proposal_id,
        proof_proposal_id=member.proposal_id,
        expected_revision_sha256=view.revision_sha256,
        reviewer="fixture",
        reviewed_at=now,
        canonical_predicate=verb,
        held_choice=choice,
    )
    before = db.read_bytes()
    forged = choice.model_copy(
        update={"decision": replace(choice.decision, native_literal_choice_id="0" * 64)}
    )
    with pytest.raises(ReviewPatchCommandError, match="exact offer"):
        service.plan_held(request.model_copy(update={"held_choice": forged}))
    assert db.read_bytes() == before
    if native_required:
        omitted_native = choice.model_copy(
            update={"decision": replace(choice.decision, native_literal_choice_id=None)}
        )
        with pytest.raises(ReviewPatchCommandError, match="complete native source"):
            service.plan_held(request.model_copy(update={"held_choice": omitted_native}))
        assert db.read_bytes() == before
        forged_identity = choice.model_copy(
            update={"decision": replace(choice.decision, existing_identity_id="org_foreign")}
        )
        with pytest.raises(ReviewPatchCommandError, match="exact retained identity"):
            service.plan_held(request.model_copy(update={"held_choice": forged_identity}))
        assert db.read_bytes() == before
    if selected_participants:
        wrong = selected_participants[0].model_copy(update={"exact_text": "Cedar"})
        forged_role = choice.model_copy(
            update={"decision": replace(choice.decision, native_literal_participants=(wrong,))}
        )
        with pytest.raises(ReviewPatchCommandError, match="exact.*source participants"):
            service.plan_held(request.model_copy(update={"held_choice": forged_role}))
        assert db.read_bytes() == before
    if participant_mode == "one_rejected":
        rejected_role = choice.model_copy(
            update={
                "decision": replace(
                    choice.decision,
                    native_literal_participants=tuple(
                        offer.identity for offer in native.participants
                    ),
                )
            }
        )
        with pytest.raises(ReviewPatchCommandError, match="exact approved reuse authority"):
            service.plan_held(request.model_copy(update={"held_choice": rejected_role}))
        assert db.read_bytes() == before
    plan = service.plan_held(request)
    assert plan.prepared_event is None
    prepared = plan.construction.prepared_assertion.accepted_record
    assert isinstance(prepared, Assertion)
    assert (
        prepared.relation_text == expected_expression
        and prepared.object_value == native.option.object.text
    )
    assert prepared.qualifiers.get("time") == expected_time
    assert prepared.qualifiers["modality"] == "actual"
    if native_manner:
        assert prepared.qualifiers["manner"] == "publicly"
    else:
        assert "manner" not in prepared.qualifiers
    assert tuple(p.exact_text for p in prepared.object_participants) == (
        tuple(item.exact_text for item in selected_participants)
    )
    assert tuple(p.entity_id for p in prepared.object_participants) == tuple(
        item.record_id for item in selected_participants
    )
    statement = plan.construction.statement_evidence
    assert statement.exact_text == native.option.statement.text
    assert prepared.subject_source and prepared.subject_source.matches(statement)
    assert prepared.subject_source.exact_text == native.option.subject.text
    assert prepared.literal_object_source and prepared.literal_object_source.matches(statement)
    assert prepared.literal_object_source.exact_text == native.option.object.text
    review = plan.construction.review
    legacy_choice_id = sha256(
        json.dumps(
            (
                review.event_id,
                review.ingestion_run_id,
                review.source_id,
                review.representation_id,
                review.text_view_id,
                statement.text_view_digest,
                review.source_text_sha256,
                review.token_artifact_sha256,
                native.option.model_dump(mode="json"),
            ),
            sort_keys=True,
        ).encode()
    ).hexdigest()
    assert native.choice_id != legacy_choice_id
    if participant_mode == "native_action_embedded":
        legacy_choice = choice.model_copy(
            update={"decision": replace(choice.decision, native_literal_choice_id=legacy_choice_id)}
        )
        with pytest.raises(ReviewPatchCommandError, match="exact offer"):
            service.plan_held(request.model_copy(update={"held_choice": legacy_choice}))
        assert db.read_bytes() == before
    if native_report:
        assert prepared.epistemic_scope.value == "source_report"
        assert prepared.attribution_basis is AttributionBasis.DIRECT_DOCUMENT
        assert plan.construction.identity is not None
        assert prepared.subject_entity_id == plan.construction.identity.id
        assert prepared.object_entity_id is None and not prepared.object_participants
    assert db.read_bytes() == before
    command = ReviewPatchCommitCommandInput(
        displayed_plan=plan,
        decision=ReviewPatchCommitInput(
            patch_id=member.proposal_id,
            proof_proposal_id=member.proposal_id,
            expected_board_revision_sha256=request.expected_revision_sha256,
            expected_plan_revision_sha256=plan.revision_sha256,
            decision="approve",
        ),
    )
    if participant_mode == "reject_patch":
        reject = command.model_copy(
            update={
                "decision": command.decision.model_copy(
                    update={"decision": "reject", "reason": "Decline statement"}
                )
            }
        )
        receipt = service.commit(reject)
        assert len(receipt.results) == 1 and receipt.results[0].proposal_id == member.proposal_id
        with sqlite_ledger_transaction(db, create=False) as ledger:
            assert not ledger.list_assertions() and not ledger.list_organizations()
            for item in selected_participants:
                pending_role = ledger.get_proposed_change(item.proposal_id)
                assert (
                    pending_role is not None and pending_role.review_status is ReviewStatus.PENDING
                )
        after = db.read_bytes()
        assert service.commit(reject) == receipt and db.read_bytes() == after
        return
    original_save = SQLiteLedgerRepository.save_review_patch_decision_receipt

    def fail_after_statement(
        repository: SQLiteLedgerRepository, receipt: ReviewPatchDecisionReceipt
    ) -> None:
        original_save(repository, receipt)
        assert repository.list_assertions() and not repository.list_events()
        raise RuntimeError("late source-only receipt fault")

    with monkeypatch.context() as fault:
        fault.setattr(
            SQLiteLedgerRepository, "save_review_patch_decision_receipt", fail_after_statement
        )
        with pytest.raises(RuntimeError, match="late source-only receipt fault"):
            service.commit(command)
    assert db.read_bytes() == before
    receipt = service.commit(command)
    with sqlite_ledger_transaction(db, create=False) as ledger:
        (saved,) = ledger.list_assertions()
        assert saved == prepared and not ledger.list_events()
        assert len(ledger.list_organizations()) == 1 + len(selected_participants)
        assert not any(row.name == "Cedar" for row in ledger.list_organizations())
        if participant_mode == "one_approved":
            reused = [r for r in receipt.results if r.disposition == "reused_accepted"]
            assert (
                len(reused) == 1
                and reused[0].proposal_id == native.participants[1].identity.proposal_id
            )
        root = ledger.get_proposed_change(member.proposal_id)
        assert root is not None and root.review_status is ReviewStatus.PENDING
    with sqlite_ledger_transaction(db, create=False, immediate=True) as ledger:
        reject_proposed_change(
            ReviewProposedChangeInput(
                member.proposal_id, "fixture", now, reason="Reject optional Event"
            ),
            ledger,
        )
    after = db.read_bytes()
    validate_event_proposals_acceptance(db, archive_path, (receipt.results[-1].proposal_id,))
    if native_manner or participant_mode == "none":
        with sqlite_ledger_transaction(db, create=False) as ledger:
            proposal = ledger.get_proposed_change(receipt.results[-1].proposal_id)
            assert proposal is not None and proposal.accepted_json is not None
            qualifier = "manner" if native_manner else "time"
            wrong = "privately" if native_manner else "By April 2025"
            for altered_qualifiers in (
                {**prepared.qualifiers, qualifier: wrong},
                {key: value for key, value in prepared.qualifiers.items() if key != qualifier},
            ):
                altered = proposal.model_copy(
                    update={
                        "accepted_json": {
                            **proposal.accepted_json,
                            "qualifiers": altered_qualifiers,
                        }
                    }
                )
                with pytest.raises(ValueError, match="Accepted literal differs"):
                    validate_event_proposal_acceptance(db, archive_path, ledger)(altered)
    if participant_mode == "both" or native_required:
        import shutil
        import sqlite3

        from kotekomi_adapters.sqlite_ledger import ImmutableRecordConflict

        tampered_state = tmp_path / "tampered-role-receipt"
        shutil.copytree(db.parent, tampered_state)
        tampered_db = tampered_state / db.name
        altered = receipt.model_dump(mode="json")
        if native_required:
            altered["review_request"]["held_choice"]["decision"]["native_literal_choice_id"] = (
                "0" * 64
            )
        else:
            removed = altered["review_request"]["held_choice"]["decision"][
                "native_literal_participants"
            ].pop()
            altered["results"] = [
                r for r in altered["results"] if r["proposal_id"] != removed["proposal_id"]
            ]
        altered["receipt_sha256"] = ""
        rehashed = ReviewPatchDecisionReceipt.model_validate_json(json.dumps(altered))
        assert rehashed.receipt_sha256 != receipt.receipt_sha256
        with sqlite_ledger_transaction(tampered_db, create=False, immediate=True) as ledger:
            with pytest.raises(ImmutableRecordConflict):
                ledger.save_review_patch_decision_receipt(rehashed)
        # Physical corruption of the isolated copy, not an application mutation route.
        with sqlite3.connect(tampered_db) as connection:
            assert (
                connection.execute(
                    "UPDATE review_patch_decision_receipts SET payload_json = ? WHERE id = ?",
                    (rehashed.model_dump_json(), rehashed.id),
                ).rowcount
                == 1
            )
        with sqlite_ledger_transaction(tampered_db, create=False) as ledger:
            proposal = ledger.get_proposed_change(receipt.results[-1].proposal_id)
            assert proposal is not None
            with pytest.raises(ValueError, match="exact human decision receipt"):
                validate_event_proposal_acceptance(tampered_db, tampered_state / "archive", ledger)(
                    proposal
                )
        if participant_mode == "native_action_embedded":
            # An exact old choice ID is legitimate only for its own historical
            # decision. Stripping the two new locators must not downgrade v2.
            old_review = review.model_dump(mode="json")
            old_review["reviewed_native_literal_id"] = legacy_choice_id
            with sqlite3.connect(tampered_db) as connection:
                assert (
                    connection.execute(
                        "UPDATE event_construction_reviews SET payload_json = ? WHERE id = ?",
                        (json.dumps(old_review), review.id),
                    ).rowcount
                    == 1
                )
                assert (
                    connection.execute(
                        "UPDATE review_patch_decision_receipts SET payload_json = ? WHERE id = ?",
                        (receipt.model_dump_json(), receipt.id),
                    ).rowcount
                    == 1
                )
            for downgrade_receipt in (False, True):
                if downgrade_receipt:
                    altered["review_request"]["held_choice"]["decision"][
                        "native_literal_choice_id"
                    ] = legacy_choice_id
                    altered["receipt_sha256"] = ""
                    downgrade = ReviewPatchDecisionReceipt.model_validate_json(json.dumps(altered))
                    with sqlite3.connect(tampered_db) as connection:
                        assert (
                            connection.execute(
                                "UPDATE review_patch_decision_receipts "
                                "SET payload_json = ? WHERE id = ?",
                                (downgrade.model_dump_json(), receipt.id),
                            ).rowcount
                            == 1
                        )
                with sqlite_ledger_transaction(tampered_db, create=False) as ledger:
                    proposal = ledger.get_proposed_change(receipt.results[-1].proposal_id)
                    assert proposal is not None and proposal.accepted_json is not None
                    body = dict(proposal.accepted_json)
                    del body["subject_source"], body["literal_object_source"]
                    stripped = proposal.model_copy(update={"accepted_json": body})
                    with pytest.raises(ValueError, match="exact human decision receipt"):
                        validate_event_proposal_acceptance(
                            tampered_db, tampered_state / "archive", ledger
                        )(stripped)
    assert service.commit(command) == receipt and db.read_bytes() == after
    with sqlite_ledger_transaction(db, create=False) as ledger:
        assert (
            ledger.list_assertions() == (saved,)
            and not ledger.list_events()
            and not ledger.list_relationships()
        )
    _assert_literal_statement_reachability(db, saved, "Northstar", capsys)


@pytest.mark.parametrize("reject_context", (False, True))
def test_ordinary_native_literal_participants_reach_one_statement(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    reject_context: bool,
) -> None:
    from datetime import UTC, datetime

    from kotekomi_application.committed_graph_delta import read_committed_graph_prefix
    from kotekomi_application.graph_patch_review import build_review_patch_board
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput, plan_review_patch
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_application.proposed_change_review import (
        ReviewProposedChangeInput,
        reject_proposed_change,
    )

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    source = "Mira collaborated with Atlas and Harbor, teams that funded Cedar."
    rows = [
        ("Mira", "PROPN", "nsubj", 2),
        ("collaborated", "VERB", "root", 0),
        ("with", "ADP", "case", 4),
        ("Atlas", "PROPN", "obl", 2),
        ("and", "CCONJ", "cc", 6),
        ("Harbor", "PROPN", "conj", 4),
        (",", "PUNCT", "punct", 8),
        ("teams", "NOUN", "appos", 4),
        ("that", "PRON", "nsubj", 10),
        ("funded", "VERB", "acl:relcl", 8),
        ("Cedar", "PROPN", "obj", 10),
        (".", "PUNCT", "punct", 2),
    ]
    names = ("Mira", "Atlas", "Harbor", "Cedar")
    analyzer = AppositionAnalyzer(source, rows, "collaborate", verb_lemmas={"funded": "fund"})
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb=("collaborated", "funded"), subjects=names
    )
    _install_apposition_source(monkeypatch, source, names)
    previous = FixtureModelTaskRuntime.run_model_task

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if task.task_type == "hybrid_event_presentation":
            return replace(
                reply,
                raw_output=(
                    b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
                    b"reason: Fixture exact outer statement.\n"
                ),
            )
        if task.task_type == "hybrid_semantic_source_support":
            return replace(
                reply, raw_output=b"outcome: directly_supported\nreason: Fixture source."
            )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        if "collaborated" not in window:
            return ()
        assert window == tuple(word for word, *_ in rows)
        return (
            tuple(
                PredicateRoleInterval(label=label, start=start, end=end)
                for label, start, end in (("ARG0", 0, 1), ("PRED", 1, 2), ("ARG2", 2, 11))
            ),
        )

    fixture = install_predicate_argument_fixture(monkeypatch, tmp_path, frames)
    config = fixture.config_on()
    state = tmp_path / "state"
    db = state / "kotekomi.db"
    archive = LocalArchiveStore(state / "archive")
    err = StringIO()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/literal-participants",
        stdout=StringIO(),
        stderr=err,
    )
    assert result.ingestion_code == 0, err.getvalue()
    assert result.ingestion_run_id is not None
    with sqlite_ledger_transaction(db, create=False, immediate=True) as ledger:
        cold = read_committed_graph_prefix(result.ingestion_run_id, ledger, archive)
        (neighborhood,) = cold.qualified_event_neighborhoods
        assert tuple(p.span.text for p in neighborhood.object_participants) == ("Atlas", "Harbor")
        board = build_review_patch_board(result.ingestion_run_id, ledger, archive)
        patch = next(p for p in board.patches if p.source_kind == "direct_event")
        (proof,) = patch.proofs
        assert tuple(p.exact_text for p in proof.object_participants) == ("Atlas", "Harbor")
        assert not proof.object_participant_omissions
        if reject_context:
            harbor = next(
                member.proposal_id
                for member in board.members
                if member.record_id == proof.object_participants[1].entity_id
            )
            assert proof.event_attachment_proposal_id is not None
            for proposal_id in (harbor, proof.event_attachment_proposal_id):
                reject_proposed_change(
                    ReviewProposedChangeInput(
                        proposal_id,
                        "fixture-review",
                        datetime.now(UTC),
                        reason="Do not attach context",
                    ),
                    ledger,
                )
            board = build_review_patch_board(result.ingestion_run_id, ledger, archive)
            patch = next(p for p in board.patches if p.source_kind == "direct_event")
            (proof,) = patch.proofs
            assert patch.status == "ready" and proof.event_attachment_proposal_id is None
            assert tuple(p.exact_text for p in proof.object_participants) == ("Atlas",)
            assert len(proof.object_participant_omissions) == 1
        request = ReviewPatchPlanInput(
            ingestion_run_id=result.ingestion_run_id,
            patch_id=patch.id,
            proof_proposal_id=proof.proposal_id,
            expected_revision_sha256=board.revision_sha256,
            reviewer="fixture-review",
            reviewed_at=datetime.now(UTC),
        )
        preview = plan_review_patch(
            request,
            ledger,
            archive,
            validate_event_proposal_acceptance(db, state / "archive", ledger),
        )
        assert not ledger.list_assertions()
    _commit_literal_review_fixture(preview, config, db, tmp_path, capsys)
    with sqlite_ledger_transaction(db, create=False) as ledger:
        (saved,) = ledger.list_assertions()
        assert saved.relation_text == "collaborated"
        assert saved.object_value == "with Atlas and Harbor, teams that funded Cedar"
        assert saved.object_entity_id is None
        assert tuple(p.exact_text for p in saved.object_participants) == (
            ("Atlas",) if reject_context else ("Atlas", "Harbor")
        )
        assert all(
            "role" not in participant.model_dump(mode="json")
            for participant in saved.object_participants
        )
        assert (saved.qualified_event_id is None) == reject_context
        assert not any(
            row.name == "Cedar" for row in (*ledger.list_actors(), *ledger.list_organizations())
        )
        accepted_base = ledger.read_current_accepted_graph_base()
        wrong = saved.model_copy(
            update={
                "object_participants": (
                    saved.object_participants[0].model_copy(update={"exact_text": "Other"}),
                )
            }
        )
        forged = accepted_base.model_copy(
            update={
                "records": tuple(
                    wrong if row.id == saved.id else row for row in accepted_base.records
                )
            }
        )
        with pytest.raises(ValueError, match="Object participant differs"):
            type(accepted_base).model_validate_json(forged.model_dump_json())
        assert not ledger.list_relationships()
        assert len(ledger.list_review_patch_decision_receipts()) == 1
        assert read_committed_graph_prefix(result.ingestion_run_id, ledger, archive) == cold
    _assert_literal_statement_reachability(db, saved, "Mira", capsys)


def seed_literal_subject_review_fixture(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    unasserted_prefix: bool = True,
    nested_unresolved: bool = False,
) -> tuple[Path, str, str]:
    """One real ordinary disposable literal source review, shared by CLI/browser tests."""
    from kotekomi_application.graph_patch_review_commands import ReviewPatchRunInput
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    source = ("[7] " if unasserted_prefix else "") + "The agreement between Mira and Harbor caused "
    source += "ISO certification delays." if nested_unresolved else "delays."
    rows = [
        ("The", "DET", "det", 2),
        ("agreement", "NOUN", "nsubj", 7),
        ("between", "ADP", "case", 4),
        ("Mira", "PROPN", "nmod", 2),
        ("and", "CCONJ", "cc", 6),
        ("Harbor", "PROPN", "conj", 4),
        ("caused", "VERB", "root", 0),
        ("delays", "NOUN", "obj", 7),
        (".", "PUNCT", "punct", 7),
    ]
    if nested_unresolved:
        assert not unasserted_prefix
        rows[-2:] = [
            ("ISO", "PROPN", "compound", 9),
            ("certification", "NOUN", "compound", 10),
            ("delays", "NOUN", "obj", 7),
            (".", "PUNCT", "punct", 7),
        ]
    offset = 3 if unasserted_prefix else 0
    if unasserted_prefix:
        rows = [
            ("[", "PUNCT", "punct", 2),
            ("7", "NUM", "discourse", 10),
            ("]", "PUNCT", "punct", 2),
            *(
                (word, pos, relation, head + offset if head else 0)
                for word, pos, relation, head in rows
            ),
        ]
    analyzer = AppositionAnalyzer(source, rows, "cause")
    names = ("Mira", "Harbor", "ISO") if nested_unresolved else ("Mira", "Harbor")
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb="caused", subjects=names
    )
    _install_apposition_source(monkeypatch, source, names)
    previous = FixtureModelTaskRuntime.run_model_task

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if (
            nested_unresolved
            and task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and b"candidate_text: ISO" in task.rendered_input
        ):
            return replace(
                reply,
                raw_output=(
                    b"referentiality: specific_entity\ncontextual_kind: other\n"
                    b"discourse_role: modifier\nsupport: s1\n"
                ),
            )
        if task.task_type == "hybrid_event_presentation":
            return replace(
                reply,
                raw_output=(
                    b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
                    b"reason: Fixture exact complete source statement.\n"
                ),
            )
        if task.task_type == "hybrid_semantic_source_support":
            if nested_unresolved:
                packet = json.loads(task.rendered_input.decode().splitlines()[-1])
                (reference,) = packet["literal_source_scope"]["references"]
                assert reference["status"] == "unresolved" and reference["role"] == "object"
                assert source[reference["start"] : reference["end"]] == "ISO"
            return replace(
                reply, raw_output=b"outcome: directly_supported\nreason: Fixture source."
            )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        return reply

    if not unasserted_prefix:
        monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        if "caused" not in window:
            return ()
        assert window == tuple(row[0] for row in rows)
        return (
            tuple(
                PredicateRoleInterval(label=label, start=start, end=end)
                for label, start, end in (
                    ("ARG0", offset, offset + 6),
                    ("PRED", offset + 6, offset + 7),
                    ("ARG1", offset + 7, offset + (10 if nested_unresolved else 8)),
                )
            ),
        )

    fixture = install_predicate_argument_fixture(monkeypatch, tmp_path, frames)
    config = fixture.config_on()
    err = StringIO()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/literal-source-subject",
        stdout=StringIO(),
        stderr=err,
    )
    assert result.ingestion_code == 0, err.getvalue()
    assert result.ingestion_run_id is not None
    service = create_review_patch_command_service(
        load_config(config_path=config, ledger_path_override=None, archive_path_override=None)
    )
    board = service.board(ReviewPatchRunInput(ingestion_run_id=result.ingestion_run_id))
    if not unasserted_prefix:
        (patch,) = board.patches
        assert patch.status == "ready" and patch.source_kind == "direct_event"
        return config, result.ingestion_run_id, patch.id
    assert not board.patches
    (held,) = tuple(
        m
        for m in board.members
        if m.record_type == "Event"
        and isinstance(record := m.proposed_body.get("record"), dict)
        and record.get("name") == "caused"
    )
    return config, result.ingestion_run_id, held.proposal_id


def test_ordinary_qualified_literal_subject_reaches_graph_patch_without_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from datetime import UTC, datetime

    from kotekomi_application.committed_graph_delta import read_committed_graph_prefix
    from kotekomi_application.graph_patch_review import build_review_patch_board
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput, plan_review_patch

    config, run_id, patch_id = seed_literal_subject_review_fixture(
        tmp_path, monkeypatch, unasserted_prefix=False, nested_unresolved=True
    )
    db = tmp_path / "state/kotekomi.db"
    archive = LocalArchiveStore(db.parent / "archive")
    with sqlite_ledger_transaction(db, create=False) as ledger:
        prefix = read_committed_graph_prefix(run_id, ledger, archive)
        assert not any(delta.qualified_subject_edges for delta in prefix.deltas)
        (neighborhood,) = prefix.qualified_event_neighborhoods
        assert neighborhood.subject_edge_id is None
        assert neighborhood.literal_assertion_proposal_id is not None
        assert neighborhood.subject_expression is not None
        assert neighborhood.subject_expression.text == "The agreement between Mira and Harbor"
        assert neighborhood.predicate_expression.text == "caused"
        assert neighborhood.literal_object.text == "ISO certification delays"
        board = build_review_patch_board(run_id, ledger, archive)
        patch = next(patch for patch in board.patches if patch.id == patch_id)
        (proof,) = patch.proofs
        assert patch.status == "ready" and not proof.dependency_proposal_ids
        assert proof.event_attachment_proposal_id is None
        assert proof.subject_source and proof.source_relation and proof.literal_object_source
        assert not proof.object_participants
        assert not ledger.list_assertions()
        from kotekomi_application.graph_patch_review_held import has_exact_held_event_source

        (event_candidate,) = tuple(m for m in board.members if m.record_type == "Event")
        assert event_candidate.held_reason == "source_statement_already_qualified"
        assert not has_exact_held_event_source(event_candidate)
        preview = plan_review_patch(
            ReviewPatchPlanInput(
                ingestion_run_id=run_id,
                patch_id=patch.id,
                proof_proposal_id=proof.proposal_id,
                expected_revision_sha256=board.revision_sha256,
                reviewer="fixture",
                reviewed_at=datetime.now(UTC),
            ),
            ledger,
            archive,
            validate_event_proposal_acceptance(db, db.parent / "archive", ledger),
        )
    _commit_literal_review_fixture(preview, config, db, tmp_path, capsys)
    with sqlite_ledger_transaction(db, create=False) as ledger:
        (saved,) = ledger.list_assertions()
        assert saved.subject_value == "The agreement between Mira and Harbor"
        assert saved.subject_entity_id is None and saved.object_entity_id is None
        assert saved.relation_text == "caused" and saved.object_value == "ISO certification delays"
        assert saved.subject_source and saved.source_relation and saved.literal_object_source
        assert not saved.object_participants
        assert (
            not ledger.list_events()
            and not ledger.list_actors()
            and not ledger.list_organizations()
        )
        assert read_committed_graph_prefix(run_id, ledger, archive) == prefix
        assert len(ledger.list_review_patch_decision_receipts()) == 1
        cold_board = build_review_patch_board(run_id, ledger, archive)
        (cold_event,) = tuple(m for m in cold_board.members if m.record_type == "Event")
        assert cold_event == event_candidate
        assert not has_exact_held_event_source(cold_event)
    graph_args = ["--ledger-path", str(db), "--format", "json"]
    assert cli.main(["retrieval", "build-graph", *graph_args]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "retrieval",
                "query-graph",
                "--seed-assertion",
                saved.id,
                "--maximum-hops",
                "1",
                "--maximum-hits",
                "5",
                "--context-profile",
                "retrieval-validation-v1",
                *graph_args,
            ]
        )
        == 0
    )
    record = json.loads(capsys.readouterr().out)
    (hit,) = record["hits"]
    (evidence,) = hit["source_evidence"]
    assert evidence["subject_source"] == saved.subject_source.model_dump(mode="json")
    assert evidence["source_relation"] == saved.source_relation.model_dump(mode="json")
    assert evidence["literal_object_source"] == saved.literal_object_source.model_dump(mode="json")


@pytest.mark.parametrize("approve", (True, False))
def test_ordinary_complete_native_literal_subject_reviews_without_identity(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, approve: bool
) -> None:
    from datetime import UTC, datetime

    from kotekomi_application.event_construction_review import EventConstructionDecisionInput
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommitCommandInput,
        ReviewPatchShowInput,
    )
    from kotekomi_application.graph_patch_review_held import HeldReviewPatchPlan
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
    from kotekomi_application.held_event_construction import HeldEventChoice
    from kotekomi_domain import AssertionType, AttributionBasis, SourceAuthority
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    config, run_id, patch_id = seed_literal_subject_review_fixture(tmp_path, monkeypatch)
    db = tmp_path / "state/kotekomi.db"
    service = create_review_patch_command_service(
        load_config(config_path=config, ledger_path_override=None, archive_path_override=None)
    )
    view = service.show(ReviewPatchShowInput(ingestion_run_id=run_id, patch_id=patch_id))
    choices = view.held_choices
    assert choices is not None and choices.supported and not choices.subject_choices
    native = choices.native_literal_choice
    assert native is not None and native.option.subject_name is None
    assert native.option.subject.text == "The agreement between Mira and Harbor"
    assert native.option.object.text == "delays" and not native.participants
    assert native.option.unasserted_prefix is not None
    assert native.option.unasserted_prefix.text == "[7] "
    decision = EventConstructionDecisionInput(
        candidate_start=native.option.subject.start,
        candidate_end=native.option.subject.end,
        exact_text=native.option.subject.text,
        identity_kind=None,
        identity_decision="literal_source",
        identity_name=None,
        existing_identity_id=None,
        predicate="caused",
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        reviewer="fixture",
        native_literal_choice_id=native.choice_id,
    )
    choice = HeldEventChoice(packet_sha256=choices.packet_sha256, decision=decision)
    request = ReviewPatchPlanInput(
        ingestion_run_id=run_id,
        patch_id=patch_id,
        proof_proposal_id=patch_id,
        expected_revision_sha256=view.revision_sha256,
        reviewer=decision.reviewer,
        reviewed_at=datetime.now(UTC),
        canonical_predicate=decision.predicate,
        held_choice=choice,
    )
    before = db.read_bytes()
    from kotekomi_application.graph_patch_review_commands import ReviewPatchCommandError

    for wrong in (
        replace(decision, exact_text="Mira"),
        replace(decision, native_literal_choice_id="0" * 64),
    ):
        invalid = request.model_copy(
            update={"held_choice": choice.model_copy(update={"decision": wrong})}
        )
        with pytest.raises(ReviewPatchCommandError):
            service.plan_held(invalid)
        assert db.read_bytes() == before
    plan = service.plan_held(request)
    assert db.read_bytes() == before
    assert plan.prepared_event is None and plan.construction.identity is None
    assert plan.construction.occurrence is None
    plan = HeldReviewPatchPlan.model_validate_json(plan.model_dump_json())
    command = ReviewPatchCommitCommandInput(
        displayed_plan=plan,
        decision=ReviewPatchCommitInput(
            patch_id=patch_id,
            proof_proposal_id=patch_id,
            expected_board_revision_sha256=view.revision_sha256,
            expected_plan_revision_sha256=plan.revision_sha256,
            decision="approve" if approve else "reject",
            reason="Fixture reviewed source choice",
        ),
    )
    receipt = service.commit(command)
    assert service.commit(command) == receipt
    if approve:
        after = service.show(
            ReviewPatchShowInput(ingestion_run_id=run_id, patch_id=patch_id)
        ).held_choices
        assert after is not None and not after.supported and after.native_literal_choice is None
        assert "already reviewed" in (after.hold_reason or "")
    with sqlite_ledger_transaction(db, create=False) as ledger:
        assert (
            not ledger.list_actors()
            and not ledger.list_organizations()
            and not ledger.list_events()
        )
        assert len(ledger.list_assertions()) == int(approve)
        if approve:
            (saved,) = ledger.list_assertions()
            assert saved.subject_entity_id is None and saved.object_entity_id is None
            assert saved.subject_value == native.option.subject.text
            assert saved.relation_text == "caused" and saved.object_value == "delays"
            assert saved.subject_source and saved.source_relation and saved.literal_object_source
            assert len(receipt.results) == 1 and receipt.results[0].record_type == "Assertion"
            original = ledger.get_proposed_change(patch_id)
            assert original is not None and original.review_status is ReviewStatus.PENDING
            proposal = ledger.get_proposed_change(receipt.results[0].proposal_id)
            assert proposal is not None
            validate_event_proposal_acceptance(db, db.parent / "archive", ledger)(proposal)
        else:
            assert len(receipt.results) == 1 and receipt.results[0].disposition == "rejected"


@pytest.mark.parametrize(
    "case", ("supported", "legacy", "wrong_attachment", "negated", "conditional", "nli_neutral")
)
def test_ordinary_exact_native_purpose_is_source_qualifier_not_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], case: str
) -> None:
    from datetime import UTC, datetime

    from kotekomi_application.committed_graph_delta import read_committed_graph_prefix
    from kotekomi_application.graph_patch_review import build_review_patch_board
    from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput, plan_review_patch
    from kotekomi_application.hybrid_document_orchestration import HybridStageId
    from kotekomi_application.hybrid_event_semantics import (
        HybridEventSemanticsPreview,
        build_hybrid_event_semantics_preview,
        canonical_hybrid_event_semantics_preview_bytes,
        native_literal_binding_matches_route,
    )
    from kotekomi_application.hybrid_event_semantics_preview import (
        load_hybrid_event_semantics_preview,
    )
    from kotekomi_application.ingestion_inspection_reader import load_committed_paragraph_receipts
    from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
    from kotekomi_application.proposed_change_review import (
        ReviewProposedChangeInput,
        reject_proposed_change,
    )
    from kotekomi_application.semantic_proposition import (
        NaturalLanguageInferenceExecution,
        NaturalLanguageInferenceInput,
    )
    from kotekomi_pipelines.hybrid_document_ingestion import (
        _FixtureNli,  # pyright: ignore[reportPrivateUsage]
    )

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        install_predicate_argument_fixture,
    )

    if case == "legacy":
        from kotekomi_application import hybrid_event_semantics_preview as event_owner
        from kotekomi_pipelines import hybrid_document_ingestion as ingestion_owner

        for owner in (event_owner, ingestion_owner):
            monkeypatch.setattr(
                owner, "HYBRID_EVENT_SEMANTICS_POLICY_ID", "hybrid_event_semantics_v25"
            )
            monkeypatch.setattr(owner, "NATIVE_LITERAL_ROLE_POLICY_ID", "native_literal_roles_v8")
    source = "Mira opened depot for relief."
    rows = [
        ("Mira", "PROPN", "nsubj", 2),
        ("opened", "VERB", "root", 0),
        ("depot", "NOUN", "obj", 2),
        ("for", "ADP", "case", 5),
        ("relief", "NOUN", "obl", 3 if case == "wrong_attachment" else 2),
        (".", "PUNCT", "punct", 2),
    ]
    analyzer = AppositionAnalyzer(source, rows, "open")
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb="opened", subjects=("Mira",)
    )
    _install_apposition_source(monkeypatch, source, ("Mira",), kinds={"Mira": "person"})
    previous = FixtureModelTaskRuntime.run_model_task
    presentations: list[bytes] = []
    supports: list[bytes] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if task.task_type == "hybrid_mention_interpretation":
            return replace(
                reply,
                raw_output=(
                    b"referentiality: specific_entity\ncontextual_kind: person\n"
                    b"discourse_role: actor\nsupport: s1\n"
                ),
            )
        if task.task_type == "hybrid_event_presentation":
            presentations.append(task.rendered_input)
            polarity = "negated" if case == "negated" else "affirmed"
            modality = "hypothetical" if case == "conditional" else "actual"
            return replace(
                reply,
                raw_output=(
                    f"polarity: {polarity}\nmodality: {modality}\n"
                    "attribution: source_narrator\nreason: Fixture presentation.\n"
                ).encode(),
            )
        if task.task_type == "hybrid_semantic_source_support":
            supports.append(task.rendered_input)
            return replace(
                reply, raw_output=b"outcome: directly_supported\nreason: Fixture source."
            )
        if task.task_type == "hybrid_standing_fact_proposal":
            return replace(reply, raw_output=b"abstain: no_supported_standing_fact")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    original_nli = _FixtureNli.classify

    def nli(
        runtime: _FixtureNli, request: NaturalLanguageInferenceInput
    ) -> NaturalLanguageInferenceExecution:
        result = original_nli(runtime, request)
        return (
            replace(result, entailment_score=0.01, neutral_score=0.98)
            if case == "nli_neutral"
            else result
        )

    monkeypatch.setattr(_FixtureNli, "classify", nli)

    def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
        assert window == tuple(word for word, *_ in rows)
        return (
            tuple(
                PredicateRoleInterval(label=label, start=start, end=end)
                for label, start, end in (
                    ("ARG0", 0, 1),
                    ("PRED", 1, 2),
                    ("ARG1", 2, 3),
                    ("ARGM-PRP", 3, 5),
                )
            ),
        )

    config = install_predicate_argument_fixture(monkeypatch, tmp_path, frames).config_on()
    state = tmp_path / "state"
    db = state / "kotekomi.db"
    archive = LocalArchiveStore(state / "archive")
    err = StringIO()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/source-purpose",
        stdout=StringIO(),
        stderr=err,
    )
    assert result.ingestion_code == 0, err.getvalue()
    run_id = result.ingestion_run_id
    assert run_id is not None
    with sqlite_ledger_transaction(db, create=False, immediate=True) as ledger:
        (receipt,) = load_committed_paragraph_receipts(run_id, ledger, archive)
        hp6 = receipt.stage_outputs[HybridStageId.HP6_EVENT_SEMANTICS]
        assert isinstance(hp6, HybridEventSemanticsPreview)
        prefix = read_committed_graph_prefix(run_id, ledger, archive)
        pending = tuple(
            p
            for p in ledger.list_proposed_changes()
            if p.proposed_json.get("record_type") == "Assertion"
        )
        assert not ledger.list_assertions()
        if case in ("legacy", "wrong_attachment"):
            assert (
                not presentations
                and not supports
                and not pending
                and not prefix.qualified_event_neighborhoods
            )
            return
        assert len(presentations) == 1 and b"fixed source purpose | for relief" in presentations[0]
        if case in ("negated", "conditional"):
            assert not supports and not pending and not prefix.qualified_event_neighborhoods
            return
        assert len(supports) == 1 and b"Mira opened depot for relief" in supports[0]
        assert b"source_purpose" in supports[0] and b"not a separate realized action" in supports[0]
        if case == "nli_neutral":
            assert not pending and not prefix.qualified_event_neighborhoods
            return
        (claim_change,) = pending
        claim = ProposedAssertion.model_validate_json(
            json.dumps(claim_change.proposed_json["record"])
        )
        assert claim.object_value == "depot" and claim.qualifiers["purpose"] == "for relief"
        assert claim.qualifiers.get("manner") is None
        (neighborhood,) = prefix.qualified_event_neighborhoods
        assert neighborhood.purpose is not None and neighborhood.purpose.text == "for relief"
        assert neighborhood.literal_object.text == "depot" and neighborhood.modality == "actual"
        assert native_literal_binding_matches_route(
            "native_literal_roles_v9", "hybrid_event_semantics_v26"
        )
        assert not native_literal_binding_matches_route(
            "native_literal_roles_v9", "hybrid_event_semantics_v25"
        )
        (assessment,) = hp6.direct_assessments
        assert assessment.bound.purpose is not None
        altered = assessment.model_copy(
            update={
                "bound": assessment.bound.model_copy(
                    update={
                        "purpose": assessment.bound.purpose.model_copy(
                            update={"start": assessment.bound.purpose.start + 4, "text": "relief"}
                        )
                    }
                )
            }
        )
        fields = {name: getattr(hp6, name) for name in type(hp6).model_fields}
        forged = build_hybrid_event_semantics_preview(
            **{**fields, "direct_assessments": (altered,)}
        )
        payload = canonical_hybrid_event_semantics_preview_bytes(forged)
        archive.put_hybrid_event_semantics_preview(forged, payload, sha256(payload).hexdigest())
        with pytest.raises(
            ValueError, match="Specialist direct assessment differs from retained source roles"
        ):
            load_hybrid_event_semantics_preview(forged.id, ledger, archive)
        assert load_hybrid_event_semantics_preview(hp6.id, ledger, archive) == hp6
        board = build_review_patch_board(run_id, ledger, archive)
        patch = next(p for p in board.patches if p.source_kind == "direct_event")
        (proof,) = patch.proofs
        if proof.event_attachment_proposal_id is not None:
            reject_proposed_change(
                ReviewProposedChangeInput(
                    proof.event_attachment_proposal_id,
                    "fixture-review",
                    datetime.now(UTC),
                    reason="No optional event",
                ),
                ledger,
            )
            board = build_review_patch_board(run_id, ledger, archive)
            patch = next(p for p in board.patches if p.source_kind == "direct_event")
            (proof,) = patch.proofs
        preview = plan_review_patch(
            ReviewPatchPlanInput(
                ingestion_run_id=run_id,
                patch_id=patch.id,
                proof_proposal_id=proof.proposal_id,
                expected_revision_sha256=board.revision_sha256,
                reviewer="fixture-review",
                reviewed_at=datetime.now(UTC),
            ),
            ledger,
            archive,
            validate_event_proposal_acceptance(db, state / "archive", ledger),
        )
    _commit_literal_review_fixture(preview, config, db, tmp_path, capsys)
    with sqlite_ledger_transaction(db, create=False) as ledger:
        (saved,) = ledger.list_assertions()
        assert saved.relation_text == "opened" and saved.object_value == "depot"
        assert (
            saved.qualifiers["purpose"] == "for relief" and saved.qualifiers.get("manner") is None
        )
        assert not ledger.list_events() and not ledger.list_relationships()
        assert read_committed_graph_prefix(run_id, ledger, archive) == prefix

    graph_args = ["--ledger-path", str(db), "--format", "json"]
    assert cli.main(["retrieval", "build-graph", *graph_args]) == 0
    capsys.readouterr()
    assert (
        cli.main(
            [
                "retrieval",
                "query-graph",
                "--seed-assertion",
                saved.id,
                "--maximum-hops",
                "1",
                "--maximum-hits",
                "5",
                "--context-profile",
                "retrieval-validation-v1",
                *graph_args,
            ]
        )
        == 0
    )
    (hit,) = json.loads(capsys.readouterr().out)["hits"]
    (evidence,) = hit["source_evidence"]
    assert evidence["qualifiers"] == saved.qualifiers
    assert saved.source_relation is not None
    assert evidence["source_relation"] == saved.source_relation.model_dump(mode="json")
