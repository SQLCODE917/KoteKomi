"""Source-owned held evidence through the real keyless HP10 writer and existing phase reader."""

import json
from dataclasses import replace
from hashlib import sha256
from io import StringIO
from pathlib import Path
from typing import Literal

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
from kotekomi_application.hybrid_document_references import (
    HybridReferencePreview,
    SourceOnlyNominalReference,
    hybrid_reference_preview_from_bytes,
)
from kotekomi_application.hybrid_event_semantics_preview import (
    _direct_source_candidate,  # pyright: ignore[reportPrivateUsage]
    _load_context,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_application.hybrid_standing_facts import (
    StandingFactPlan,
    _content_id,  # pyright: ignore[reportPrivateUsage]
    canonical_standing_fact_plan_bytes,
    load_standing_fact_plan,
    standing_fact_plan_from_bytes,
)
from kotekomi_application.mention_proposer import (
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
)
from kotekomi_application.semantic_references import (
    CoreferenceExecution,
    CoreferenceInput,
    CoreferenceSpanProposal,
)
from kotekomi_application.standing_fact_implicit_evidence import ImplicitProductEvidence
from kotekomi_domain import ProposedAssertion, ProposedChange, ReviewStatus
from kotekomi_domain.models import JsonValue
from kotekomi_pipelines import cli, ingestion_workflow
from kotekomi_pipelines.event_review_workflow import validate_event_proposal_acceptance
from kotekomi_pipelines.hybrid_document_ingestion import (
    _FixtureCoreference,  # pyright: ignore[reportPrivateUsage]
    _FixtureMentionProposer,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime
from pydantic import TypeAdapter

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    dependency_analysis,
    install_ingestion_analysis_fixtures,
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
    def __init__(self, source: str, rows: list[tuple[str, str, str, int]], lemma: str) -> None:
        super().__init__()
        self.source = source
        self.rows = rows
        self.lemma = lemma

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        if request.source_text != self.source:
            return super().analyze(request)
        return dependency_analysis(request.source_text, self.rows, self.lemma)


def _install_apposition_source(
    monkeypatch: pytest.MonkeyPatch,
    source: str,
    names: tuple[str, ...],
    *,
    kinds: dict[str, str] | None = None,
) -> None:
    def parser(_: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser(source)

    def propose(_: _FixtureMentionProposer, request: MentionProposalInput) -> MentionProposalBatch:
        return MentionProposalBatch(
            "fixture:1",
            "names",
            "1",
            (),
            0,
            0,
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


def test_organization_class_and_association_publish_as_distinct_pending_assertions(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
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
                validate(altered)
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
                validate(altered)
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
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        assert not ledger.list_assertions()


@pytest.mark.parametrize(
    ("supported", "wrong_kind", "mode"),
    [
        (True, False, "direct"),
        (False, False, "direct"),
        (True, True, "direct"),
        (True, False, "coordinated"),
        (True, False, "public_perfect"),
        (False, False, "public_perfect"),
        (True, True, "public_perfect"),
        (True, False, "governing_move"),
        (False, False, "governing_move"),
        (True, True, "governing_move"),
        (True, False, "root_report"),
        (False, False, "root_report"),
        (True, True, "root_report"),
        (True, False, "stated_report"),
        (False, False, "stated_report"),
        (True, True, "stated_report"),
        (True, False, "causal_effect"),
        (False, False, "causal_effect"),
        (True, True, "causal_effect"),
        (True, False, "sentence_window"),
        (False, False, "sentence_window"),
        (True, True, "sentence_window"),
        (True, False, "quoted_state"),
        (False, False, "quoted_state"),
        (True, True, "quoted_state"),
    ],
)
def test_direct_event_support_reaches_a_pending_assertion_without_acceptance(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    supported: bool,
    wrong_kind: bool,
    mode: Literal[
        "direct",
        "coordinated",
        "public_perfect",
        "governing_move",
        "root_report",
        "stated_report",
        "causal_effect",
        "sentence_window",
        "quoted_state",
    ],
) -> None:
    """Normal ingestion reuses the named identity, evidence, exact object and time."""
    coordinated = mode == "coordinated"
    public_perfect = mode == "public_perfect"
    governing_move = mode == "governing_move"
    root_report = mode == "root_report"
    sentence_window = mode == "sentence_window"
    quoted_state = mode == "quoted_state"
    stated_report = mode == "stated_report" or sentence_window
    causal_effect = mode == "causal_effect"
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
    analyzer: ChosenAnalyzer = AppositionAnalyzer(source, rows, "announce")
    name, verb, lemma = "Mira", "announced", "announce"
    object_value = "Beacon, an AI service for local clinics"
    time_value: str | None = "In June 2024"
    subject = name
    report_object = ""
    if coordinated:
        case = next(
            item
            for item in json.loads(
                (_CAPTURED_FIXTURES / "coordinated-event-clauses.json").read_text()
            )
            if item["case"] == "reported_that"
        )
        source = case["source"]
        subject, name, report_object, time_value = case["expected"]
        verb, lemma, object_value = "opposed", "oppose", "Cedar Foundation's revised budget"
        analyzer = CapturedParserAnalyzer("coordinated-event-clauses.json")
    if public_perfect:
        selected = next(
            row
            for row in json.loads((_CAPTURED_FIXTURES / "public-perfect-action.json").read_text())
            if row["case"] == "titled_open"
        )
        source = selected["source"]
        name, subject = "Harper Diaz", "Harper Diaz, the city treasurer,"
        verb, lemma, object_value = (
            "criticized",
            "criticize",
            "Jordan Lee's proposal for a new library",
        )
        time_value = None
        analyzer = CapturedParserAnalyzer("public-perfect-action.json")
    if governing_move:
        selected = next(
            row
            for row in json.loads(
                (_CAPTURED_FIXTURES / "governing-classification.json").read_text()
            )
            if row["case"] == "additive_single"
        )
        source = selected["source"]
        name = subject = "Ramos"
        verb, lemma, object_value = "moved", "move", 'to label Bellhaven a "dangerous area"'
        time_value = None
        analyzer = CapturedParserAnalyzer("governing-classification.json")
    if root_report:
        selected = next(
            row
            for row in json.loads((_CAPTURED_FIXTURES / "root-reported-clause.json").read_text())
            if row["case"] == "relative"
        )
        source = selected["source"]
        name = subject = "Ramos"
        verb, lemma, object_value = (
            "announced",
            "announce",
            "that the city would additionally lease Bellhaven Hall for use as a library",
        )
        time_value = "The following month"
        analyzer = CapturedParserAnalyzer("root-reported-clause.json")
    if stated_report:
        fixture = "sentence-local-events.json" if sentence_window else "report-title-nominal.json"
        selected_case = "citation_quoted_sibling" if sentence_window else "participial_nominal"
        selected = next(
            row
            for row in json.loads((_CAPTURED_FIXTURES / fixture).read_text())
            if row["case"] == selected_case
        )
        source = selected["source"]
        name = "Harper Diaz" if sentence_window else "Ramos"
        subject = f"{name}, the program director for research and outreach,"
        verb, lemma, object_value = (
            "stated",
            "state",
            "that the museum would expand access to educational resources, "
            "including Bellhaven's library, to regulated and unregulated offices",
        )
        time_value = "In May 2025"
        analyzer = CapturedParserAnalyzer(fixture)
    if quoted_state:
        selected = next(
            row
            for row in json.loads(
                (_CAPTURED_FIXTURES / "quoted-progressive-report.json").read_text()
            )
            if row["case"] == "two_closed_sentences"
        )
        source = selected["source"]
        name = subject = "Mira"
        verb, lemma = "stated", "state"
        object_value = 'that Harper Diaz was "using a public library."'
        time_value = "In June 2024"
        analyzer = CapturedParserAnalyzer("quoted-progressive-report.json")
    if causal_effect:
        selected = next(
            row
            for row in json.loads((_CAPTURED_FIXTURES / "causal-effect.json").read_text())
            if row["case"] == "simple_controller"
        )
        source = selected["source"]
        name = subject = "Cedar Foundation"
        verb, lemma, object_value = "abandon", "abandon", "a project worth millions of dollars"
        time_value = None
        analyzer = CapturedParserAnalyzer("causal-effect.json")
    phrase = (
        "has openly criticized"
        if public_perfect
        else "additionally moved"
        if governing_move
        else verb
    )
    statement = f"{subject} {phrase} {object_value}"
    if causal_effect:
        statement = f"The flood caused {subject} to {phrase} {object_value}"
    expected_kind = "organization" if mode in {"direct", "causal_effect"} else "person"
    if time_value is not None:
        statement = f"{time_value}, {statement}"
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb=verb, subjects=(name,)
    )
    _install_apposition_source(
        monkeypatch,
        source,
        (name,) if mode != "direct" else (name, "Beacon"),
        kinds={name: expected_kind} if mode != "direct" else None,
    )
    previous = FixtureModelTaskRuntime.run_model_task
    judgments: list[str] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        if (
            (wrong_kind or mode != "direct")
            and task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and f"candidate_text: {name}".encode() in task.rendered_input
        ):
            label = next(
                line.removeprefix("candidate_source: ")
                for line in task.rendered_input.decode().splitlines()
                if line.startswith("candidate_source: ")
            )
            kind = (
                ("person" if expected_kind == "organization" else "organization")
                if wrong_kind
                else expected_kind
            )
            return replace(
                reply,
                raw_output=(
                    f"referentiality: specific_entity\ncontextual_kind: {kind}\n"
                    f"discourse_role: actor\nsupport: {label}\n"
                ).encode(),
            )
        if task.task_type == "hybrid_semantic_source_support":
            judgments.append(task.rendered_input.decode())
            value = b"directly_supported" if supported else b"ambiguous"
            return replace(reply, raw_output=b"outcome: " + value + b"\nreason: Fixture source.")
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    config = write_fixture_ingestion_config(tmp_path)
    err = StringIO()
    outcome = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/direct-event",
        stdout=StringIO(),
        stderr=err,
    )
    assert outcome.ingestion_code == 0, err.getvalue()
    assert outcome.ingestion_run_id is not None
    assert len(judgments) == (0 if wrong_kind else 3 if coordinated else 1)
    if not wrong_kind:
        supported_text = statement if causal_effect else f"{subject} {phrase} {object_value}"
        assert any(supported_text in judgment for judgment in judgments)
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    (receipt_file,) = (state / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(receipt_file.read_bytes())
    stage = next(item for item in receipt.stages if item.stage_id.value == "hp6_event_semantics")
    assert stage.output_id is not None
    _, preview = archive.read_hybrid_event_semantics_preview(stage.output_id)
    if wrong_kind:
        assert not preview.direct_assessments
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            assert not any(
                item.proposed_json.get("record_type") == "Assertion"
                for item in ledger.list_proposed_changes()
            )
            assert not ledger.list_assertions()
        return
    assessments = {a.bound.predicate_label: a for a in preview.direct_assessments}
    assert set(assessments) == ({"dismiss", "oppose", "note"} if coordinated else {lemma})
    assessment = assessments[lemma]
    assert not preview.governed_enrichment_requested and not preview.event_type_assignments
    assert assessment.bound.object.text == object_value
    assert (assessment.bound.time.text if assessment.bound.time is not None else None) == time_value
    assert assessment.proposition.text == statement
    if public_perfect:
        assert assessment.bound.public_perfect_predicate is not None
        assert assessment.bound.public_perfect_predicate.auxiliary.text == "has"
        assert assessment.bound.public_perfect_predicate.manner.text == "openly"
    if governing_move:
        assert assessment.bound.governed_action is not None
        assert assessment.bound.governed_action.text == "label"
        scope = assessment.bound.governing_classification
        assert scope is not None and scope.classification.text == 'a "dangerous area"'
        assert scope.additive is not None and scope.additive.text == "additionally"
        assert scope.conditional_consequence is not None
        assert (
            scope.conditional_consequence.text
            == ", which would have forced officials to close the road"
        )
        assert "forced" not in assessment.proposition.text
    if causal_effect:
        assert assessment.bound.causal_effect is not None
        assert assessment.bound.causal_effect.cause.text == "The flood"
        assert assessment.bound.causal_effect.governor.text == "caused"
        assert assessment.bound.governed_action is None
        assert assessment.bound.subject_name.text == name
        assert assessment.bound.statement.text == source.removesuffix(".")
    if quoted_state:
        window = assessment.bound.source_sentence
        assert window is not None and window.start == 0
        assert window.text == source[: window.end] and window.end < len(source)
        assert assessment.bound.subject_name.text == "Mira"
        assert assessment.bound.governed_action is None
        assert "Ramos published" not in assessment.proposition.text
    if sentence_window:
        window = assessment.bound.source_sentence
        assert window is not None and window.start == source.index("[2]")
        assert window.text == source[window.start :]
        assert assessment.bound.subject_name.start == source.index(name)
        assert "Ramos described" not in assessment.proposition.text
    if stated_report:
        assert assessment.bound.subject_name.text == name
        assert assessment.bound.subject.text == subject
        assert assessment.bound.reported_unasserted_context is None
        assert assessment.bound.governed_action is None
        assert "would expand" in assessment.proposition.text
        assert "regulated and unregulated offices" in assessment.proposition.text
    if root_report:
        assert assessment.bound.reported_unasserted_context is not None
        assert assessment.bound.reported_unasserted_context.text == ', criticizing "red tape"'
        assert "criticizing" not in assessment.proposition.text
        assert "would additionally lease" in assessment.proposition.text
        assert assessment.bound.governed_action is None
    if coordinated:
        assert assessment.bound.coordinated_clause is not None
        assert assessment.bound.coordinated_clause.clause.text == f"{verb} {object_value}"
        assert 'dismissed the proposal as "risky"' in assessment.bound.statement.text
        assert "dismissed" not in assessment.proposition.text
        root_assessment = assessments["dismiss"]
        assert root_assessment.bound.coordinated_clause is None
        assert root_assessment.bound.object.text == 'the proposal as "risky"'
        assert (
            root_assessment.proposition.text
            == f'{time_value}, {subject} dismissed the proposal as "risky"'
        )
        assert "opposed" not in root_assessment.bound.statement.text
        reported = assessments["note"]
        assert reported.bound.coordinated_clause is not None
        assert reported.bound.coordinated_clause.clause.text == f"noted {report_object}"
        assert reported.proposition.text == f"{time_value}, {subject} noted {report_object}"
        assert (
            "dismissed" not in reported.proposition.text
            and "opposed" not in reported.proposition.text
        )
        assert reported.bound.governed_action is None
    else:
        assert assessment.bound.coordinated_clause is None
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
        assert len(events) == (
            4
            if coordinated or governing_move or quoted_state
            else 3
            if root_report or sentence_window
            else 2
            if stated_report or causal_effect
            else 1
        )
        assert all(event.review_status is ReviewStatus.PENDING for event in events)
        assert not ledger.list_assertions()
        if sentence_window or quoted_state:
            target = ledger.get_evidence_target(assessment.proposition.evidence_target_id)
            assert target is not None and target.exact_text == source
        if stated_report or quoted_state:
            assert not any(
                p.proposed_json.get("record_type") == "Assertion"
                and isinstance(record := p.proposed_json.get("record"), dict)
                and record.get("relation_label") == "role_description"
                for p in ledger.list_proposed_changes()
            )
        if not supported:
            assert not direct
            return
        claims = {
            claim.relation_label: (item, claim)
            for item in direct
            for claim in [
                ProposedAssertion.model_validate_json(json.dumps(item.proposed_json["record"]))
            ]
        }
        assert set(claims) == set(assessments)
        proposal, claim = claims[lemma]
        assert proposal.review_status is ReviewStatus.PENDING
        assert claim.relation_label == lemma
        assert claim.object_value == object_value
        if public_perfect:
            assert claim.qualifiers == {
                "polarity": "affirmed",
                "modality": "actual",
                "aspect": "present_perfect",
                "manner": "openly",
            }
        elif governing_move:
            assert claim.qualifiers == {
                "polarity": "affirmed",
                "modality": "actual",
                "governed_action_modality": "prospective",
                "discourse_additive": "additionally",
            }
        elif causal_effect:
            assert claim.qualifiers == {
                "polarity": "affirmed",
                "modality": "actual",
                "cause": "The flood",
                "causal_governor": "caused",
            }
        else:
            assert claim.qualifiers["time"] == time_value
        assert claim.subject_entity_id is not None
        validator = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        validator(proposal)
        if coordinated:
            for role, expected_object, incomplete in (
                ("dismiss", 'the proposal as "risky"', "the proposal"),
                ("note", report_object, report_object.removeprefix("that ")),
            ):
                additional, owned = claims[role]
                assert additional.review_status is ReviewStatus.PENDING
                assert owned.subject_entity_id == claim.subject_entity_id
                assert owned.object_value == expected_object
                assert owned.qualifiers["time"] == time_value
                assert owned.qualifiers["modality"] == "actual"
                validator(additional)
                body = json.loads(json.dumps(additional.proposed_json))
                body["record"]["object_value"] = incomplete
                with pytest.raises(ValueError, match="direct Event Assertion differs"):
                    validator(additional.model_copy(update={"proposed_json": body}))
        for field in (
            "source",
            "predicate",
            "object",
            "trace",
            "preview",
            *(("reported_content",) if root_report or stated_report or quoted_state else ()),
            *(
                ("aspect", "manner")
                if public_perfect
                else ("governed_action_modality", "discourse_additive")
                if governing_move
                else ("cause", "causal_governor", "modality")
                if causal_effect
                else ("time",)
            ),
        ):
            body = json.loads(json.dumps(proposal.proposed_json))
            changed = proposal
            if field == "source":
                changed = proposal.model_copy(update={"source_id": "src_foreign"})
            elif field == "predicate":
                body["record"]["relation_label"] = "approve"
            elif field == "object":
                body["record"]["object_value"] = "Beacon"
            elif field == "reported_content":
                body["record"]["object_value"] = (
                    object_value.replace("would expand", "expanded")
                    if stated_report
                    else object_value.replace('was "using', "used").removesuffix('"')
                    if quoted_state
                    else object_value.replace("would additionally lease", "leased")
                )
            elif field == "time":
                body["record"]["qualifiers"]["time"] = "In July 2024"
            elif field == "aspect":
                body["record"]["qualifiers"]["aspect"] = "simple_past"
            elif field == "manner":
                body["record"]["qualifiers"]["manner"] = "quietly"
            elif field == "governed_action_modality":
                body["record"]["qualifiers"][field] = "actual"
            elif field == "discourse_additive":
                body["record"]["qualifiers"][field] = "reportedly"
            elif causal_effect and field in {"cause", "causal_governor", "modality"}:
                body["record"]["qualifiers"][field] = "forged"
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
    cold = capsys.readouterr().out
    assert all(item.proposition.id in cold for item in assessments.values())


_CAPTURED_FIXTURES = Path(__file__).parents[2] / "application" / "tests" / "fixtures"
_THREAT_PREVIOUS = "Riverton Foundation requested support. "
_THREAT_CURRENT = (
    "After Northlake Council rejected a proposal, the council threatened "
    "to terminate its agreement with the foundation."
)


class CapturedParserAnalyzer(ChosenAnalyzer):
    """Replay exact pinned CPU Stanza records at the external analysis Port."""

    def __init__(self, *fixture_names: str) -> None:
        super().__init__()
        self.captured: dict[str, LinguisticAnalysis] = {}
        for fixture_name in fixture_names:
            for row in json.loads((_CAPTURED_FIXTURES / fixture_name).read_text()):
                self.captured[row["source"]] = TypeAdapter(LinguisticAnalysis).validate_python(
                    row["analysis"]
                )

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        result = self.captured.get(request.source_text)
        return result if result is not None else super().analyze(request)


@pytest.mark.parametrize(
    ("report", "reference_state"),
    (
        (False, "supported"),
        (False, "missing"),
        (True, "supported"),
        (True, "missing"),
        (True, "wrong"),
    ),
    ids=("threat", "threat-missing", "report", "report-missing", "report-wrong"),
)
def test_direct_event_consumes_owned_reference_roles_through_normal_ingestion(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    report: bool,
    reference_state: str,
) -> None:
    current = (
        "The following month, Rivera announced that she would permit members to use the archive."
        if report
        else _THREAT_CURRENT
    )
    source = _THREAT_PREVIOUS + current
    analyzer = CapturedParserAnalyzer("governed-threat-parser.json", "referenced-report.json")
    install_ingestion_analysis_fixtures(
        monkeypatch,
        analyzer=analyzer,
        event_verb=("announced", "permit") if report else ("threatened", "terminate"),
    )
    named_kinds = {
        "Riverton Foundation": "organization",
        **({"Rivera": "person"} if report else {"Northlake Council": "organization"}),
    }
    names = (
        {"she": "Riverton Foundation" if reference_state == "wrong" else "Rivera"}
        if report
        else {
            "the council": "Northlake Council",
            "its": "Northlake Council",
            "the foundation": "Riverton Foundation",
        }
    )
    _install_apposition_source(
        monkeypatch, source, tuple(named_kinds) + tuple(names), kinds=named_kinds
    )

    def coreference(_: _FixtureCoreference, request: CoreferenceInput) -> CoreferenceExecution:
        antecedent = names.get(request.target_text)
        clusters = ()
        if antecedent:
            start = request.source_text.index(antecedent)
            clusters = (
                (
                    CoreferenceSpanProposal(start, start + len(antecedent)),
                    CoreferenceSpanProposal(request.target_start, request.target_end),
                ),
            )
        return CoreferenceExecution(
            "fixture-coreference",
            "1",
            "fixture-coreference-resource",
            clusters,
            0,
            repr(clusters).encode(),
        )

    monkeypatch.setattr(_FixtureCoreference, "propose", coreference)
    previous = FixtureModelTaskRuntime.run_model_task
    support_inputs: list[str] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        rendered = task.rendered_input.decode()
        kind = next(
            (kind for name, kind in named_kinds.items() if f"candidate_text: {name}\n" in rendered),
            None,
        )
        if (
            task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and kind is not None
        ):
            label = next(
                line.removeprefix("candidate_source: ")
                for line in rendered.splitlines()
                if line.startswith("candidate_source: ")
            )
            return replace(
                reply,
                raw_output=(
                    f"referentiality: specific_entity\ncontextual_kind: {kind}\n"
                    "discourse_role: participant\nsupport: " + label + "\n"
                ).encode(),
            )
        if task.execution_spec.schema_id == "semantic_reference_candidate_validation_text_v1":
            verdict = (
                "unclear"
                if reference_state == "missing"
                and ("target_reference: she" if report else "target_reference: the foundation")
                in rendered
                else "supported"
            )
            return replace(
                reply, raw_output=f"verdict: {verdict}\nreason: Source fixture.\n".encode()
            )
        if task.task_type == "hybrid_semantic_source_support":
            support_inputs.append(rendered)
            return replace(
                reply, raw_output=b"outcome: directly_supported\nreason: Source fixture."
            )
        return reply

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", scripted)
    config = write_fixture_ingestion_config(tmp_path)
    err = StringIO()
    outcome = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/referenced-event",
        stdout=StringIO(),
        stderr=err,
    )
    assert outcome.ingestion_code == 0, err.getvalue()
    assert outcome.ingestion_run_id is not None
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    (receipt_file,) = (state / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(receipt_file.read_bytes())
    stage = next(item for item in receipt.stages if item.stage_id.value == "hp6_event_semantics")
    assert stage.output_id is not None
    _, preview = archive.read_hybrid_event_semantics_preview(stage.output_id)
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        direct = [
            item
            for item in ledger.list_proposed_changes()
            if isinstance(lineage := item.proposed_json.get("hybrid_lineage"), dict)
            and "direct_event_complete_proposition_id" in lineage
        ]
        assert not ledger.list_assertions()
        if report:
            reference_stage = next(
                x for x in receipt.stages if x.stage_id.value == "hp2_references"
            )
            assert reference_stage.output_id is not None
            references = hybrid_reference_preview_from_bytes(
                archive.read_hybrid_reference_preview(reference_stage.output_id)
            )
            (reference,) = (
                r for r in references.reference_decisions if r.reference_span.text == "she"
            )
            if reference_state == "missing":
                assert reference.status.value != "resolved"
            else:
                assert reference.status.value == "resolved"
                (antecedent_id,) = reference.antecedent_span_ids
                assert references.antecedent_spans_by_id()[antecedent_id].text == names["she"]
        if reference_state != "supported":
            assert not support_inputs and not preview.direct_assessments and not direct
            return
        assert len(support_inputs) == 1
        (assessment,) = preview.direct_assessments
        if report:
            (resolved,) = assessment.resolved_references
            assert assessment.outer_subject_reference is None
            assert (
                assessment.bound.governed_action is None
                and not assessment.bound.required_references
            )
            assert assessment.bound.reported_subject_reference == resolved.occurrence
            assert resolved.antecedent.text == "Rivera" and not resolved.possessive
            assert assessment.subject_candidate_id == resolved.antecedent_candidate_id
            assert assessment.object_value == "that Rivera would permit members to use the archive"
            assert (
                assessment.proposition.text
                == "The following month, Rivera announced that Rivera would permit "
                "members to use the archive"
            )
            assert current in support_inputs[0]
            assert not assessment.bound.reference_bindings_match(
                (resolved.model_copy(update={"possessive": True}),), assessment.subject_candidate_id
            )
            assert not assessment.bound.reference_bindings_match(
                assessment.resolved_references, "mnc_" + "0" * 24
            )
            # Reuse the ordinary captured HP2 context, rather than mock a forged proof.
            context = _load_context(preview.parent_preview_id, ledger, archive)
            event = next(
                x
                for x in preview.source_grounded_events
                if x.id == assessment.source_grounded_event_id
            )
            trigger = context.triggers[event.trigger_id]
            seg = context.segments[trigger.source_segment_id]
            reference_decision = next(
                r for r in context.references.reference_decisions if r.id == resolved.decision_id
            )
            semantic = next(
                r
                for r in context.references.semantic_reference_decisions
                if r.id == reference_decision.semantic_reference_decision_id
            )
            observations = context.references.coreference_observations
            assert _direct_source_candidate(context, event, trigger, seg) is not None
            for damaged in (
                context.references.model_copy(
                    update={
                        "coreference_observations": tuple(
                            o.model_copy(update={"source_text_sha256": "0" * 64})
                            if o.id == semantic.observation_id
                            else o
                            for o in observations
                        )
                    }
                ),
                context.references.model_copy(
                    update={
                        "reference_decisions": tuple(
                            r.model_copy(
                                update={"semantic_reference_decision_id": "srd_" + "0" * 24}
                            )
                            if r.id == resolved.decision_id
                            else r
                            for r in context.references.reference_decisions
                        )
                    }
                ),
                context.references.model_copy(
                    update={
                        "reference_decisions": tuple(
                            r.model_copy(
                                update={
                                    "reference_span": r.reference_span.model_copy(
                                        update={"node_id": "nod_foreign"}
                                    )
                                }
                            )
                            if r.id == resolved.decision_id
                            else r
                            for r in context.references.reference_decisions
                        )
                    }
                ),
            ):
                assert (
                    _direct_source_candidate(
                        replace(context, references=damaged), event, trigger, seg
                    )
                    is None
                )
            expected_qualifiers = {
                "polarity": "affirmed",
                "modality": "actual",
                "time": "The following month",
            }
        else:
            assert len(assessment.resolved_references) == 3
            assert assessment.outer_subject_reference == assessment.resolved_references[0]
            assert assessment.bound.governed_action is not None
            assert assessment.bound.governed_action.text == "terminate"
            assert "reported_subject_reference" not in assessment.bound.model_dump(mode="json")
            assert (
                assessment.object_value
                == "to terminate Northlake Council's agreement with Riverton Foundation"
            )
            assert _THREAT_PREVIOUS.rstrip() in support_inputs[0]
            assert assessment.proposition.text == (
                "After Northlake Council rejected a proposal, Northlake Council threatened "
                "to terminate Northlake Council's agreement with Riverton Foundation"
            )
            expected_qualifiers = {
                "polarity": "affirmed",
                "modality": "actual",
                "governed_action_modality": "prospective",
                "time": "After Northlake Council rejected a proposal",
            }
        (proposal,) = direct
        claim = ProposedAssertion.model_validate_json(json.dumps(proposal.proposed_json["record"]))
        assert proposal.review_status is ReviewStatus.PENDING
        assert claim.relation_label == ("announce" if report else "threaten")
        assert (
            claim.object_value == assessment.object_value
            and claim.qualifiers == expected_qualifiers
        )
        assert set(claim.evidence_target_ids) == {assessment.proposition.evidence_target_id}
        validator = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        validator(proposal)
        for field, value in (
            ("reference_decision_ids", ["rfd_" + "0" * 24]),
            ("subject_candidate_id", "mnc_" + "0" * 24),
        ):
            body = json.loads(json.dumps(proposal.proposed_json))
            body["hybrid_lineage"][field] = value
            with pytest.raises(ValueError, match="direct Event Assertion differs"):
                validator(proposal.model_copy(update={"proposed_json": body}))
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


@pytest.mark.parametrize("one_held", [False, True])
def test_exact_actor_title_roles_survive_normal_ingestion_and_cold_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    one_held: bool,
) -> None:
    case = json.loads((_CAPTURED_FIXTURES / "actor-role-titles.json").read_text())[0]
    source = case["source"]
    analyzer = CapturedParserAnalyzer("actor-role-titles.json")
    install_ingestion_analysis_fixtures(monkeypatch, analyzer=analyzer, event_verb="criticized")

    _install_apposition_source(
        monkeypatch,
        source,
        ("Morgan", "Avery Chen", "Lakeside Foundation"),
        kinds={"Morgan": "person", "Avery Chen": "person"},
    )
    previous = FixtureModelTaskRuntime.run_model_task
    hypotheses: set[str] = set()

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        rendered = task.rendered_input.decode()
        if task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3":
            label = next(
                line.removeprefix("candidate_source: ")
                for line in rendered.splitlines()
                if line.startswith("candidate_source: ")
            )
            kind = "organization" if "candidate_text: Lakeside Foundation" in rendered else "person"
            return replace(
                reply,
                raw_output=(
                    f"referentiality: specific_entity\ncontextual_kind: {kind}\n"
                    f"discourse_role: actor\nsupport: {label}\n"
                ).encode(),
            )
        if task.task_type == "hybrid_standing_fact_qualification":
            line = next(
                line
                for line in rendered.splitlines()
                if line.startswith("complete_proposition_json: ")
            )
            hypothesis = json.loads(line.split(": ", 1)[1])
            hypotheses.add(hypothesis)
            value = (
                "ambiguous"
                if one_held and "Avery Chen" in hypothesis
                else "supported_standing_fact"
            )
            return replace(reply, raw_output=f"outcome: {value}\nreason: Fixture source.".encode())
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
                "https://example.test/actor-title-roles",
            ]
        )
        == 0
    )
    assert capsys.readouterr().err == ""
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    (path,) = (state / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(path.read_bytes())
    stage = next(s for s in receipt.stages if s.stage_id.value == "hp10_standing_facts")
    assert stage.output_id is not None
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        plan = load_standing_fact_plan(stage.output_id, ledger, archive)
        roles = [d for d in plan.drafts if d.implicit_actor_role is not None]
        assert len(roles) == 2 and all(
            d.relation_start is None and d.relation_end is None for d in roles
        )
        assert {(d.subject_text, d.object_text) for d in roles} == {
            ("Morgan", "the city treasurer"),
            ("Avery Chen", "Lakeside Foundation chair"),
        }
        assert hypotheses == {
            "The source describes Morgan's role as the city treasurer.",
            "The source describes Avery Chen's role as Lakeside Foundation chair.",
        }
        manifest = load_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id, archive)
        (work,) = manifest.work_items
        assert (
            validate_hybrid_paragraph_receipt(receipt, manifest, work, ledger, archive).receipt
            == receipt
        )
        pending = [
            c
            for c in ledger.list_proposed_changes()
            if c.proposed_json.get("record_type") == "Assertion"
        ]
        assert len(pending) == (1 if one_held else 2)
        assert not ledger.list_assertions()
        validate = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        for proposal in pending:
            claim = ProposedAssertion.model_validate_json(
                json.dumps(proposal.proposed_json["record"])
            )
            assert claim.relation_label == "role_description"
            assert claim.object_entity_id is None and claim.subject_entity_id is not None
            assert claim.object_value in {"the city treasurer", "Lakeside Foundation chair"}
            assert proposal.review_status is ReviewStatus.PENDING
            validate(proposal)
            for field in ("role_form", "value", "subject"):
                body = json.loads(json.dumps(proposal.proposed_json))
                if field == "role_form":
                    body["hybrid_lineage"]["implicit_actor_role"]["title_form"] = "wrong"
                elif field == "value":
                    body["record"]["object_value"] = "chair of an invented organization"
                else:
                    body["record"]["subject_entity_id"] = "act_" + "0" * 24
                with pytest.raises(ValueError, match="implicit Actor role differs"):
                    validate(proposal.model_copy(update={"proposed_json": body}))
        assert not ledger.list_assertions()


@pytest.mark.parametrize("control", ("supported", "unresolved", "modal", "foreign_context"))
def test_source_only_literal_status_survives_normal_ingestion_and_replay(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    control: str,
) -> None:
    previous_sentence = "In March 2024, the council issued a revised timetable. "
    status = (
        "The March timetable might not be final."
        if control == "modal"
        else "The March timetable is not final."
    )
    source = previous_sentence + status
    analyzer = CapturedParserAnalyzer("negated-literal-status.json")
    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer, event_verb="no-fixture-event"
    )
    _install_apposition_source(monkeypatch, source, ("In March 2024", "March timetable"))

    def coreference(_: _FixtureCoreference, request: CoreferenceInput) -> CoreferenceExecution:
        def span(text: str) -> CoreferenceSpanProposal:
            start = request.source_text.index(text)
            return CoreferenceSpanProposal(start, start + len(text))

        clusters = ((span("a revised timetable"), span("The March timetable")),)
        return CoreferenceExecution(
            "fixture-coreference",
            "1",
            "fixture-coreference-resource",
            clusters,
            0,
            repr(clusters).encode(),
        )

    monkeypatch.setattr(_FixtureCoreference, "propose", coreference)
    if control == "foreign_context":
        original = HybridReferencePreview.source_only_nominal_references

        def corrupt_context(
            preview: HybridReferencePreview,
        ) -> tuple[SourceOnlyNominalReference, ...]:
            return tuple(
                replace(
                    item,
                    observation=item.observation.model_copy(
                        update={"source_text_sha256": "0" * 64}
                    ),
                )
                for item in original(preview)
            )

        monkeypatch.setattr(
            HybridReferencePreview, "source_only_nominal_references", corrupt_context
        )
    previous = FixtureModelTaskRuntime.run_model_task
    hypotheses: list[str] = []
    status_proposal_tasks: list[str] = []

    def scripted(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        reply = previous(runtime, task)
        rendered = task.rendered_input.decode()
        if task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3":
            label = next(
                line.removeprefix("candidate_source: ")
                for line in rendered.splitlines()
                if line.startswith("candidate_source: ")
            )
            referentiality = (
                "anaphoric" if "candidate_text: March timetable" in rendered else "specific_entity"
            )
            return replace(
                reply,
                raw_output=(
                    f"referentiality: {referentiality}\ncontextual_kind: other\n"
                    f"discourse_role: object\nsupport: {label}\n"
                ).encode(),
            )
        if task.execution_spec.schema_id == "semantic_reference_candidate_validation_text_v1":
            verdict = "unclear" if control == "unresolved" else "supported"
            return replace(
                reply, raw_output=f"verdict: {verdict}\nreason: Source fixture.\n".encode()
            )
        if task.task_type == "hybrid_standing_fact_proposal" and status in rendered:
            status_proposal_tasks.append(rendered)
        if task.task_type == "hybrid_standing_fact_qualification":
            line = next(
                line
                for line in rendered.splitlines()
                if line.startswith("complete_proposition_json: ")
            )
            hypotheses.append(json.loads(line.split(": ", 1)[1]))
            return replace(
                reply, raw_output=b"outcome: supported_standing_fact\nreason: Exact source fixture."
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
                "https://example.test/nominal-status",
            ]
        )
        == 0
    )
    assert capsys.readouterr().err == ""
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    (receipt_file,) = (state / "archive" / "extraction" / "paragraph-receipts").glob("*.json")
    receipt = hybrid_paragraph_receipt_from_bytes(receipt_file.read_bytes())
    stage = next(s for s in receipt.stages if s.stage_id.value == "hp10_standing_facts")
    assert stage.output_id is not None
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        plan = load_standing_fact_plan(stage.output_id, ledger, archive)
        drafts = [d for d in plan.drafts if d.source_owned_literal_status is not None]
        pending = [
            p
            for p in ledger.list_proposed_changes()
            if isinstance(lineage := p.proposed_json.get("hybrid_lineage"), dict)
            and "source_owned_literal_status" in lineage
        ]
        assert not ledger.list_assertions()
        assert not status_proposal_tasks
        if control != "supported":
            assert not drafts and not pending and not hypotheses
            return
        (draft,) = drafts
        (proposal,) = pending
        assert draft.model_run_id is None and draft.extraction_task_id is None
        assert draft.subject_candidate_id is None and draft.object_candidate_id is None
        assert hypotheses == [status]
        claim = ProposedAssertion.model_validate_json(json.dumps(proposal.proposed_json["record"]))
        assert proposal.review_status is ReviewStatus.PENDING
        assert (claim.subject_value, claim.relation_label, claim.object_value) == (
            "The March timetable",
            "is not",
            "final",
        )
        assert claim.subject_entity_id is None and claim.object_entity_id is None
        assert draft.source_owned_literal_status is not None
        reference = draft.source_owned_literal_status
        references = hybrid_reference_preview_from_bytes(
            archive.read_hybrid_reference_preview(plan.reference_preview_id)
        )
        (nominal,) = references.source_only_nominal_references()
        resolved, prior, specialist_span = (
            nominal.decision,
            nominal.antecedent,
            nominal.selected_candidate,
        )
        assert (
            reference.reference_decision_id,
            reference.semantic_reference_decision_id,
            reference.antecedent_span_id,
            reference.antecedent_candidate_id,
        ) == (resolved.id, resolved.semantic_reference_decision_id, prior.id, specialist_span.id)
        assert prior.text == "a revised timetable"
        assert specialist_span.source_candidate_id is None
        assert resolved.reference_span.text == "March timetable"
        validator = validate_event_proposal_acceptance(
            state / "kotekomi.db", state / "archive", ledger
        )
        validator(proposal)
        for field, value in (
            ("reference_decision_id", "rfd_" + "0" * 24),
            ("semantic_reference_decision_id", "srd_" + "0" * 24),
            ("antecedent_candidate_id", "cfa_" + "0" * 24),
            ("antecedent_span_id", "rsp_" + "0" * 24),
            ("linguistic_trace_id", "xst_" + "0" * 24),
        ):
            changed = json.loads(json.dumps(proposal.proposed_json))
            changed["hybrid_lineage"]["source_owned_literal_status"][field] = value
            with pytest.raises(ValueError, match="source-owned literal status differs"):
                validator(proposal.model_copy(update={"proposed_json": changed}))
        assert not ledger.list_assertions()
