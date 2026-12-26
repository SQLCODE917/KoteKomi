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
from kotekomi_application.hybrid_standing_facts import (
    StandingFactPlan,
    _content_id,  # pyright: ignore[reportPrivateUsage]
    canonical_standing_fact_plan_bytes,
    load_standing_fact_plan,
    standing_fact_plan_from_bytes,
)
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_application.standing_fact_implicit_evidence import ImplicitProductEvidence
from kotekomi_domain.models import JsonValue
from kotekomi_pipelines import cli, ingestion_workflow
from kotekomi_pipelines.hybrid_document_ingestion import (
    _FixtureMentionProposer,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    dependency_analysis,
    install_ingestion_analysis_fixtures,
    named_mentions,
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


class ProductAnalyzer(ChosenAnalyzer):
    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        if request.source_text != SOURCE:
            return super().analyze(request)
        return dependency_analysis(request.source_text, ROWS, "announce")


@pytest.mark.parametrize("kind", ("product", "person"))
def test_keyless_apposition_replays_as_blocked_standing_phase_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    kind: str,
) -> None:
    install_ingestion_analysis_fixtures(monkeypatch, analyzer=ProductAnalyzer())

    def parser(_: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser(SOURCE)

    def propose(_: _FixtureMentionProposer, proposal: MentionProposalInput) -> MentionProposalBatch:
        return named_mentions(("Beacon",), proposal)

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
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
        analyzer=ProductAnalyzer(),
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
