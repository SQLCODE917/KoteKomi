from __future__ import annotations

import hashlib
import json

import pytest
from kotekomi_application import (
    StandingFactDraft,
    StandingFactHoldReason,
    StandingFactObjectMapping,
    build_standing_fact_draft,
    build_standing_fact_proposition,
    derive_source_copy_view,
    resolve_standing_fact_relation,
    standing_fact_candidate_occurrence_selector,
    standing_fact_source_hold_reasons,
)
from kotekomi_application.context_planning import SourceSegment
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticEvidence,
    EventEntityLinguisticToken,
)
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    build_extraction_stage_trace,
)
from kotekomi_application.hybrid_event_trigger_preview import source_occurrences
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    MentionCandidate,
)
from kotekomi_application.hybrid_standing_fact_model_output import (
    StandingFactObjectKind,
    StandingFactProposal,
    StandingFactProposalBatch,
    parse_standing_fact_output,
)
from kotekomi_application.hybrid_standing_facts import (
    StandingFactCandidateProposition,
    StandingFactDecision,
    StandingFactDisposition,
    StandingFactEventAlternative,
    StandingFactPlan,
    _decision_id,  # pyright: ignore[reportPrivateUsage]
    _existing_events,  # pyright: ignore[reportPrivateUsage]
    _intersecting_trigger_ids,  # pyright: ignore[reportPrivateUsage]
    _qualification_task_input,  # pyright: ignore[reportPrivateUsage]
    _task_input,  # pyright: ignore[reportPrivateUsage]
    admits_standing_fact_source_value_subject,
    build_standing_fact_assertion,
    build_standing_fact_candidate_proposition,
    native_literal_status_draft,
)
from kotekomi_application.ingestion_inspection import (
    ParagraphAnnotationProfile,
    Span,
    StandingFactAnnotation,
    inspection_records,
)
from kotekomi_application.predicate_argument_receipt import (
    PredicateArgumentFrame,
    PredicateArgumentOutput,
    PredicateArgumentReceipt,
    PredicateArgumentRole,
    PredicateRoleInterval,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.source_token_windows import source_token_windows
from kotekomi_domain import AttributionBasis


def test_event_bearing_source_does_not_preempt_an_independent_standing_fact() -> None:
    source = "Dario Amodei is Anthropic's chief executive and criticized Stargate."
    draft = _draft(
        relation="is",
        object_literal="Anthropic's chief executive",
    )

    reasons = standing_fact_source_hold_reasons(draft, source)

    assert reasons == ()
    assert StandingFactHoldReason.EVENT_ROUTE_REQUIRED not in reasons


def test_amodei_07_keeps_an_independent_standing_fact_beside_three_events() -> None:
    source = (
        "Anthropic's strategy has mirrored Amodei's views toward Trump; in a Facebook "
        "post ahead of the 2024 presidential election, Amodei urged his associates to "
        'vote for vice president Kamala Harris over Trump, describing him as a "feudal '
        'warlord". '
    )
    draft = _draft(
        source=source,
        subject_text="Anthropic",
        subject_start=0,
        relation="strategy has mirrored",
        relation_start=12,
        object_literal="Amodei's views toward Trump",
        object_start=34,
    )

    reasons = standing_fact_source_hold_reasons(
        draft,
        source,
        event_trigger_ranges=(
            (130, 135, "etd_urged"),
            (154, 158, "etd_vote"),
            (204, 214, "etd_describing"),
        ),
        mention_ranges=((34, 41, "mnc_amodei"), (56, 61, "mnc_trump")),
    )
    proposition = build_standing_fact_proposition(draft, source, "etg_" + "a" * 24)

    assert reasons == ()
    assert proposition.text == ("Anthropic's strategy has mirrored Amodei's views toward Trump.")


def test_relation_that_consumes_object_mentions_is_held_before_qualification() -> None:
    source = "Anthropic's strategy has mirrored Amodei's views toward Trump."
    draft = _draft(
        source=source,
        subject_text="Anthropic",
        subject_start=0,
        relation="mirrored Amodei's views toward Trump",
        relation_start=25,
        object_literal="Trump",
        object_start=56,
    )

    reasons = standing_fact_source_hold_reasons(
        draft,
        source,
        mention_ranges=((34, 41, "mnc_amodei"), (56, 61, "mnc_trump")),
    )

    assert StandingFactHoldReason.RELATION_OVERLAPS_MENTION in reasons
    assert StandingFactHoldReason.PROPOSITION_NOT_SOURCE_ORDERED in reasons


def test_overlapping_literal_that_cuts_a_quotation_is_held_without_repair() -> None:
    source = "Nora called the plan “a fresh start”."
    occurrences = source_occurrences(derive_source_copy_view(source))
    draft = build_standing_fact_draft(
        source_segment_id="seg_fixture",
        source_text=source,
        occurrences=occurrences,
        candidates_by_label={"c1": _candidate(source, start=0, end=4)},
        proposal=StandingFactProposal("c1", "o2-o5", StandingFactObjectKind.LITERAL, "o5-o7"),
        extraction_task_id="ext_fixture",
        model_run_id="mrn_fixture",
    )

    assert (draft.relation_start, draft.relation_end, draft.relation_label) == (
        5,
        23,
        "called the plan “a",
    )
    assert (draft.object_start, draft.object_end, draft.object_text) == (22, 35, "a fresh start")
    assert {reason.value for reason in standing_fact_source_hold_reasons(draft, source)} == {
        "proposition_not_source_ordered",
        "partial_quotation_boundary",
    }


@pytest.mark.parametrize("marks", [('"', '"'), ("“", "”"), ("“", '"')])
def test_explicit_quoted_literal_requires_the_exact_source_pair(marks: tuple[str, str]) -> None:
    left, right = marks
    source = f"Nora is {left}ready{right}."
    parsed = parse_standing_fact_output(b'fact: c1 | o2 | literal | "o3"')
    assert isinstance(parsed, StandingFactProposalBatch)
    assert not parsed.rejections

    def build() -> StandingFactDraft:
        return build_standing_fact_draft(
            source_segment_id="seg_fixture",
            source_text=source,
            occurrences=source_occurrences(derive_source_copy_view(source)),
            candidates_by_label={"c1": _candidate(source, start=0, end=4)},
            proposal=parsed.proposals[0],
            extraction_task_id="ext_fixture",
            model_run_id="mrn_fixture",
        )

    if marks == ("“", '"'):
        with pytest.raises(ValueError, match="unmatched_explicit_quotation_boundary"):
            build()
        return
    draft = build()
    assert (draft.object_start, draft.object_end, draft.object_text) == (8, 15, source[8:15])
    assert standing_fact_source_hold_reasons(draft, source) == ()


def test_explicit_quoted_literal_does_not_drop_a_qualifier() -> None:
    source = "Nora is not “ready”."
    draft = build_standing_fact_draft(
        source_segment_id="seg_fixture",
        source_text=source,
        occurrences=source_occurrences(derive_source_copy_view(source)),
        candidates_by_label={"c1": _candidate(source, start=0, end=4)},
        proposal=StandingFactProposal("c1", "o2", StandingFactObjectKind.LITERAL, '"o4"'),
        extraction_task_id="ext_fixture",
        model_run_id="mrn_fixture",
    )
    assert draft.object_text == "“ready”"
    assert standing_fact_source_hold_reasons(draft, source) == (
        StandingFactHoldReason.INCOMPLETE_OR_WRONG_ARGUMENTS,
    )


@pytest.mark.parametrize(
    ("source", "selector", "reasons"),
    [
        ("Nora is “not ready yet”.", "o4", (StandingFactHoldReason.PARTIAL_QUOTATION_BOUNDARY,)),
        (
            "Nora is not “yet ready today”.",
            "o5",
            (StandingFactHoldReason.PARTIAL_QUOTATION_BOUNDARY,),
        ),
        ("Nora is ready; Eli said “not quite yet”.", "o3", ()),
        ("Eli said “Nora is ready and Eli agreed”.", "o5", ()),
    ],
    ids=("interior-negation", "omitted-negation", "independent-clause", "quoted-statement"),
)
def test_literal_selection_respects_the_boundary_of_its_own_quotation(
    source: str, selector: str, reasons: tuple[StandingFactHoldReason, ...]
) -> None:
    subject = source.index("Nora")
    draft = build_standing_fact_draft(
        source_segment_id="seg_fixture",
        source_text=source,
        occurrences=source_occurrences(derive_source_copy_view(source)),
        candidates_by_label={"c1": _candidate(source, start=subject, end=subject + 4)},
        proposal=StandingFactProposal(
            "c1", "o4" if subject else "o2", StandingFactObjectKind.LITERAL, selector
        ),
        extraction_task_id="ext_fixture",
        model_run_id="mrn_fixture",
    )
    assert draft.object_text == "ready"
    assert standing_fact_source_hold_reasons(draft, source) == reasons


@pytest.mark.parametrize("spacing", [" ", "  "], ids=["exact-copy", "collapsed-copy"])
def test_standing_fact_catalog_retains_json_only_when_the_context_differs(spacing: str) -> None:
    source = f"The plan is{spacing}available at example.test."
    segment = SourceSegment("s2", 0, len(source), source)
    occurrences = source_occurrences(derive_source_copy_view(source))
    input_bytes = _task_input(segment, (), occurrences)

    assert b"target_source_segment: s2" in input_bytes
    assert b"word_catalog:" in input_bytes
    assert b"o4 | available" in input_bytes
    source_field = f"source_segment_text_json: {json.dumps(source, ensure_ascii=False)}".encode()
    assert (source_field in input_bytes) == (spacing == "  ")


def test_candidate_occurrence_locator_disambiguates_repeated_names() -> None:
    source = "Trump criticized a policy before officials briefed Trump."
    occurrences = source_occurrences(derive_source_copy_view(source))
    first = _candidate(source, start=0, end=5)
    second_start = source.rindex("Trump")
    second = _candidate(source, start=second_start, end=second_start + 5)

    assert standing_fact_candidate_occurrence_selector(first, source, occurrences) == "o1"
    assert standing_fact_candidate_occurrence_selector(second, source, occurrences) == "o8"


def test_candidate_occurrence_locator_maps_collapsed_copy_positions_back_to_source() -> None:
    source = "Officials  briefed  Dario  Amodei."
    occurrences = source_occurrences(derive_source_copy_view(source))
    start = source.index("Dario")
    candidate = _candidate(source, start=start, end=start + len("Dario  Amodei"))

    assert standing_fact_candidate_occurrence_selector(candidate, source, occurrences) == "o3-o4"


def test_amodei_07_model_choices_map_to_exact_source_components() -> None:
    source = "Anthropic's strategy has mirrored Amodei's views toward Trump."
    occurrences = source_occurrences(derive_source_copy_view(source))
    subject = _candidate(source, start=0, end=9)

    draft = build_standing_fact_draft(
        source_segment_id="seg_fixture",
        source_text=source,
        occurrences=occurrences,
        candidates_by_label={"c1": subject},
        proposal=StandingFactProposal(
            "c1",
            "o2-o4",
            StandingFactObjectKind.LITERAL,
            "o5-o8",
        ),
        extraction_task_id="ext_fixture",
        model_run_id="mrn_fixture",
    )

    assert draft.subject_text == "Anthropic"
    assert draft.relation_label == "strategy has mirrored"
    assert draft.object_text == "Amodei's views toward Trump"
    assert (draft.object_start, draft.object_end) == (34, 61)
    assert draft.object_mapping is StandingFactObjectMapping.EXACT_SELECTOR


def test_plan_availability_maps_a_source_value_subject_to_a_pending_assertion() -> None:
    source = "The full plan is available at www.healthyjoco.com."
    assert admits_standing_fact_source_value_subject(source)
    assert not admits_standing_fact_source_value_subject(
        "The full plan became available at www.healthyjoco.com."
    )
    occurrences = source_occurrences(derive_source_copy_view(source))
    draft = build_standing_fact_draft(
        source_segment_id="seg_plan_availability",
        source_text=source,
        occurrences=occurrences,
        candidates_by_label={},
        proposal=StandingFactProposal(
            "o1-o3",
            "o4-o6",
            StandingFactObjectKind.LITERAL,
            "o7-o9",
        ),
        extraction_task_id="ext_plan_availability",
        model_run_id="mrn_plan_availability",
    )

    assert draft.subject_candidate_id is None
    assert draft.subject_text == "The full plan"
    assert draft.relation_label == "is available at"
    assert draft.object_text == "www.healthyjoco.com"
    assert standing_fact_source_hold_reasons(draft, source) == ()
    assert (
        build_standing_fact_proposition(
            draft,
            source,
            "etg_" + "a" * 24,
        ).text
        == source
    )

    assertion = build_standing_fact_assertion(
        draft=draft,
        representation_id="rep_plan_availability",
        subject_entity_id=None,
        object_entity_id=None,
        source_id="src_" + "b" * 24,
        evidence_target_id="etg_" + "a" * 24,
    )

    assert assertion.subject_entity_id is None
    assert assertion.subject_value == "The full plan"
    assert assertion.relation_label == "is available at"
    assert assertion.object_entity_id is None
    assert assertion.object_value == "www.healthyjoco.com"
    assert assertion.attribution_basis is AttributionBasis.REPORTED_BY_SOURCE


@pytest.mark.parametrize(
    "adverse",
    (
        None,
        "no_reference",
        "swapped",
        "missing_negation",
        "competing",
        "wrong_source",
        "noncopular",
        "missing_receipt",
        "ambiguous_reference",
    ),
)
def test_native_literal_status_uses_only_complete_resolved_source_roles(
    adverse: str | None,
) -> None:
    source = "The revised timetable is not final."
    evidence = _subject_evidence(
        source,
        (
            ("The", "DET", "det", "t3"),
            ("revised", "ADJ", "amod", "t3"),
            ("timetable", "NOUN", "nsubj", "t6"),
            ("is", "AUX", "aux" if adverse == "noncopular" else "cop", "t6"),
            ("not", "PART", "advmod", "t6"),
            ("final", "ADJ", "root", None),
            (".", "PUNCT", "punct", "t6"),
        ),
    )
    candidate = _candidate(
        source + " Changed." if adverse == "wrong_source" else source, start=4, end=21
    )
    candidates = () if adverse == "no_reference" else (candidate,)
    if adverse == "ambiguous_reference":
        candidates += (_candidate(source, start=12, end=21),)
    roles = (
        (("ARG1", 5, 6), ("PRED", 3, 4), ("ARGM-NEG", 4, 5), ("ARG2", 0, 3))
        if adverse == "swapped"
        else (("ARG1", 0, 3), ("PRED", 3, 4), ("ARGM-NEG", 4, 5), ("ARG2", 5, 6))
    )
    if adverse == "missing_negation":
        roles = tuple(role for role in roles if role[0] != "ARGM-NEG")
    (window,) = source_token_windows(source, evidence.tokens)
    aligned = window.bind_echo(window.token_texts)
    raw = PredicateArgumentOutput(
        token_echo=window.token_texts,
        frames=(
            tuple(
                PredicateRoleInterval(label=label, start=start, end=end)
                for label, start, end in roles
            ),
        ),
    )
    frame = PredicateArgumentFrame(
        status="complete",
        roles=tuple(
            PredicateArgumentRole(
                label=role.label, source_range=role.source_range, token_ids=role.token_ids
            )
            for role in (aligned.project_role(label, start, end) for label, start, end in roles)
        ),
    )
    receipt = PredicateArgumentReceipt(
        parent_preview_id="fixture",
        parent_preview_sha256="a" * 64,
        linguistic_trace_id=evidence.trace_id,
        source_segment_id=evidence.source_segment_id,
        source_text_sha256=evidence.source_text_sha256,
        sentence_id="s1",
        model_fingerprint="c" * 64,
        raw_result=raw,
        raw_result_sha256=hashlib.sha256(raw.model_dump_json().encode()).hexdigest(),
        frames=(frame, frame) if adverse == "competing" else (frame,),
    )
    trace = build_extraction_stage_trace(
        trace_run_id="fixture",
        ordinal=0,
        stage_id="predicate_argument_candidates",
        stage_version="1",
        producer_id="fixture",
        source_segment_id=evidence.source_segment_id,
        source_text_sha256=evidence.source_text_sha256,
        configuration={},
        input_payload={},
        output_payload={},
        status=ExtractionStageStatus.COMPLETED,
    )
    draft = native_literal_status_draft(
        source=source,
        evidence=evidence,
        candidates=candidates,
        receipts=() if adverse == "missing_receipt" else ((trace, receipt),),
    )
    if adverse is not None:
        assert draft is None
        return
    assert draft is not None
    assert draft.subject_text == "The revised timetable"
    assert draft.relation_label == "is not"
    assert draft.object_text == "final"
    assert draft.extraction_task_id is None and draft.model_run_id is None
    assert draft.native_literal_role_binding is not None
    assert StandingFactDraft.model_validate_json(draft.model_dump_json()) == draft
    assert standing_fact_source_hold_reasons(draft, source) == ()
    assert build_standing_fact_proposition(draft, source, "etg_" + "a" * 24).text == source
    assertion = build_standing_fact_assertion(
        draft=draft,
        representation_id="rep_fixture",
        subject_entity_id=None,
        object_entity_id=None,
        source_id="src_" + "b" * 24,
        evidence_target_id="etg_" + "a" * 24,
    )
    assert assertion.subject_entity_id is None
    assert assertion.subject_value == "The revised timetable"
    assert assertion.relation_label == "is not"
    assert assertion.object_value == "final"

    # Presentation-only fixture: the complete v9 plan and retained receipt
    # closure are validated by the ingestion/HP9 replay checks.
    qualification_trace = build_extraction_stage_trace(
        trace_run_id="fixture-qualification",
        ordinal=0,
        stage_id="hybrid_standing_fact_qualification",
        stage_version="1",
        producer_id="fixture",
        source_segment_id=evidence.source_segment_id,
        source_text_sha256=evidence.source_text_sha256,
        input_record_ids=(draft.id,),
        configuration={},
        input_payload={},
        output_payload={},
        status=ExtractionStageStatus.COMPLETED,
    )
    disposition = StandingFactDisposition.PROPOSED
    qid, did, pcg = "sfq_" + "1" * 24, "pdc_" + "2" * 24, "pcg_" + "3" * 24
    decision = StandingFactDecision(
        id=_decision_id(draft.id, disposition, qid, did, (), (pcg,), ()),
        draft_id=draft.id,
        disposition=disposition,
        qualification_id=qid,
        proposition_decision_id=did,
        proposed_change_ids=(pcg,),
    )
    plan = StandingFactPlan.model_construct(
        drafts=(draft,),
        decisions=(decision,),
        traces=(qualification_trace,),
    )
    profile = ParagraphAnnotationProfile(
        text=source,
        representation_id="rep_fixture",
        paragraph_node_id="nod_fixture",
        node_start_char=0,
        text_view_id=None,
        segments=(),
        mentions=(),
        references=(),
        groundings=(),
        triggers=(),
        events=(),
        standing_facts=(
            StandingFactAnnotation(
                Span(0, 21, "The revised timetable"),
                Span(22, 28, "is not"),
                Span(29, 34, "final"),
                draft.subject_label,
                draft.relation_label,
                draft.object_selector,
                disposition.value,
            ),
        ),
        present_stages=frozenset({"hp10_standing_facts"}),
    )
    (row,) = inspection_records({"hp10_standing_facts": plan}, profile)
    assert set(row.trace_ids) == {qualification_trace.id, evidence.trace_id, trace.id}
    assert row.data["native_literal_role_binding"] == draft.native_literal_role_binding.model_dump(
        mode="json"
    )


def test_literal_object_anchor_is_completed_from_the_relation_boundary() -> None:
    source = "Anthropic's strategy has mirrored Amodei's views toward Trump."
    occurrences = source_occurrences(derive_source_copy_view(source))
    subject = _candidate(source, start=0, end=9)

    draft = build_standing_fact_draft(
        source_segment_id="seg_fixture",
        source_text=source,
        occurrences=occurrences,
        candidates_by_label={"c1": subject},
        proposal=StandingFactProposal(
            "c1",
            "o2-o4",
            StandingFactObjectKind.LITERAL,
            "o8",
        ),
        extraction_task_id="ext_fixture",
        model_run_id="mrn_fixture",
    )

    assert draft.object_text == "Amodei's views toward Trump"
    assert (draft.object_start, draft.object_end) == (34, 61)
    assert draft.object_mapping is StandingFactObjectMapping.COMPLETED_POST_RELATION
    assert (
        build_standing_fact_proposition(
            draft,
            source,
            "etg_" + "a" * 24,
        ).text
        == source
    )


def test_parallel_route_still_rejects_a_literal_absent_from_authoritative_source() -> None:
    draft = _draft(relation="is", object_literal="Anthropic's founder")

    reasons = standing_fact_source_hold_reasons(
        draft,
        "Dario Amodei is Anthropic's chief executive and criticized Stargate.",
    )

    assert reasons == (StandingFactHoldReason.LITERAL_NOT_IN_SOURCE,)


def test_event_route_owns_a_standing_relation_that_overlaps_its_trigger() -> None:
    source = 'Dario Amodei described Trump as a "feudal warlord".'
    draft = _draft(
        source=source,
        relation="described",
        object_literal='"feudal warlord"',
    )

    reasons = standing_fact_source_hold_reasons(
        draft,
        source,
        event_trigger_ranges=((13, 22, "etd_characterization"),),
    )

    assert reasons == (StandingFactHoldReason.EVENT_ROUTE_REQUIRED,)


def test_event_hold_retains_both_overlapping_alternatives_without_selecting_one() -> None:
    source = "Nora announced and scheduled two meetings."
    draft = _draft(
        source=source,
        relation="announced and scheduled",
        object_literal="two meetings",
        subject_text="Nora",
        relation_start=5,
    )
    alternatives = tuple(
        StandingFactEventAlternative(
            trigger_id="etd_" + digit * 24,
            event_id="evt_" + digit * 24,
            expression_evidence_target_id="etg_" + digit * 24,
        )
        for digit in "abc"
    )
    ranges = tuple(
        (source.index(word), source.index(word) + len(word), event.trigger_id)
        for word, event in zip(("scheduled", "announced", "meetings"), alternatives, strict=True)
    )

    assert standing_fact_source_hold_reasons(draft, source, event_trigger_ranges=ranges) == (
        StandingFactHoldReason.EVENT_ROUTE_REQUIRED,
    )
    assert (
        _existing_events(
            _intersecting_trigger_ids(draft, ranges),
            {item.trigger_id: item for item in alternatives},
        )
        == alternatives[:2]
    )


def test_event_route_owns_predicate_mapped_as_a_standing_object() -> None:
    source = "According to Beacon, Orion staff postponed the hearing; the depot remains open."
    linguistic = _subject_evidence(
        source,
        (
            ("According", "VERB", "case", "t3"),
            ("to", "ADP", "fixed", "t1"),
            ("Beacon", "PROPN", "obl", "t7"),
            (",", "PUNCT", "punct", "t3"),
            ("Orion", "PROPN", "compound", "t6"),
            ("staff", "NOUN", "nsubj", "t7"),
            ("postponed", "VERB", "root", None),
            ("the", "DET", "det", "t9"),
            ("hearing", "NOUN", "obj", "t7"),
            (";", "PUNCT", "punct", "t13"),
            ("the", "DET", "det", "t12"),
            ("depot", "NOUN", "nsubj", "t13"),
            ("remains", "VERB", "parataxis", "t7"),
            ("open", "ADJ", "xcomp", "t13"),
            (".", "PUNCT", "punct", "t7"),
        ),
    )
    displaced = _draft(
        source=source,
        subject_text="Orion",
        subject_start=source.index("Orion"),
        relation="staff",
        relation_start=source.index("staff"),
        object_literal="postponed the hearing",
    )
    independent = _draft(
        source=source,
        subject_text="depot",
        subject_start=source.index("depot"),
        relation="remains",
        relation_start=source.index("remains"),
        object_literal="open",
    )
    predicate, nominal_object = linguistic.tokens[6], linguistic.tokens[8]
    trigger = (predicate.start, predicate.end, "etd_postponed")
    nested_trigger = (nominal_object.start, nominal_object.end, "etd_hearing")

    assert standing_fact_source_hold_reasons(
        displaced,
        source,
        event_trigger_ranges=(trigger, nested_trigger),
        linguistic_evidence=linguistic,
    ) == (StandingFactHoldReason.EVENT_ROUTE_REQUIRED,)
    for draft, event_ranges, evidence in (
        (independent, (trigger, nested_trigger), linguistic),
        (displaced, (nested_trigger,), linguistic),
        (displaced, (trigger,), None),
    ):
        assert (
            standing_fact_source_hold_reasons(
                draft,
                source,
                event_trigger_ranges=event_ranges,
                linguistic_evidence=evidence,
            )
            == ()
        )

    fabricated = displaced.model_copy(update={"object_text": "an unattested action"})
    assert standing_fact_source_hold_reasons(
        fabricated,
        source,
        event_trigger_ranges=(trigger,),
        linguistic_evidence=linguistic,
    ) == (StandingFactHoldReason.LITERAL_NOT_IN_SOURCE,)
    wrong_sentence = linguistic.model_copy(
        update={
            "tokens": tuple(
                token.model_copy(update={"sentence_id": "s_foreign"})
                if token == predicate
                else token
                for token in linguistic.tokens
            )
        }
    )
    assert StandingFactHoldReason.EVENT_ROUTE_REQUIRED not in standing_fact_source_hold_reasons(
        displaced, source, event_trigger_ranges=(trigger,), linguistic_evidence=wrong_sentence
    )

    wrong_source = linguistic.model_copy(update={"source_segment_id": "seg_unrelated"})
    with pytest.raises(ValueError, match="differs from its Source segment"):
        standing_fact_source_hold_reasons(
            displaced,
            source,
            event_trigger_ranges=(trigger,),
            linguistic_evidence=wrong_source,
        )


def test_standing_relation_selector_reconstructs_exact_authoritative_characters() -> None:
    source = "Dario Amodei serves  as Anthropic's chief executive."
    occurrences = source_occurrences(derive_source_copy_view(source))

    relation = resolve_standing_fact_relation(source, occurrences, "o3-o4")

    assert relation.text == "serves  as"
    assert source[relation.start : relation.end] == relation.text


def test_standing_relation_selector_rejects_unknown_or_reversed_occurrences() -> None:
    source = "Dario Amodei serves as Anthropic's chief executive."
    occurrences = source_occurrences(derive_source_copy_view(source))

    for selector in ("o999", "o4-o3"):
        try:
            resolve_standing_fact_relation(source, occurrences, selector)
        except ValueError:
            continue
        raise AssertionError(f"Expected {selector} to be rejected.")


def _subject_evidence(
    source: str,
    rows: tuple[tuple[str, str, str, str | None], ...],
) -> EventEntityLinguisticEvidence:
    tokens: list[EventEntityLinguisticToken] = []
    cursor = 0
    for ordinal, (text, part_of_speech, relation, head_id) in enumerate(rows, 1):
        start = source.index(text, cursor)
        cursor = start + len(text)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id="s1",
                text=text,
                start=start,
                end=cursor,
                lemma=text,
                part_of_speech=part_of_speech,
                dependency_relation=relation,
                head_token_id=head_id,
            )
        )
    return EventEntityLinguisticEvidence(
        trace_id="xst_" + "a" * 24,
        source_segment_id="seg_fixture",
        source_text_sha256=hashlib.sha256(source.encode()).hexdigest(),
        producer_id="fixture",
        model_id="fixture",
        model_version="1",
        resource_identity="a" * 64,
        tokens=tuple(tokens),
    )


@pytest.mark.parametrize(
    ("subject_selector", "expected_reason"),
    [
        ("c1", "subject_is_possessive_modifier"),
        ("o1-o2", None),
    ],
)
def test_standing_subject_keeps_the_governing_head(
    subject_selector: str, expected_reason: str | None
) -> None:
    source = "Mira's note records figures."
    evidence = _subject_evidence(
        source,
        (
            ("Mira", "PROPN", "nmod:poss", "t3"),
            ("'s", "PART", "case", "t1"),
            ("note", "NOUN", "nsubj", "t4"),
            ("records", "VERB", "root", None),
            ("figures", "NOUN", "obj", "t4"),
            (".", "PUNCT", "punct", "t4"),
        ),
    )
    draft = build_standing_fact_draft(
        source_segment_id="seg_fixture",
        source_text=source,
        occurrences=source_occurrences(derive_source_copy_view(source)),
        candidates_by_label={"c1": _candidate(source, start=0, end=4)},
        proposal=StandingFactProposal(subject_selector, "o3", StandingFactObjectKind.LITERAL, "o4"),
        extraction_task_id="ext_fixture",
        model_run_id="mrn_fixture",
    )

    assert standing_fact_source_hold_reasons(draft, source) == ()
    reasons = standing_fact_source_hold_reasons(draft, source, linguistic_evidence=evidence)
    assert tuple(reason.value for reason in reasons) == (
        (expected_reason,) if expected_reason else ()
    )
    if expected_reason is None:
        assert draft.subject_text == "Mira's note"
        assert draft.subject_candidate_id is None
        assert build_standing_fact_proposition(draft, source, "etg_" + "a" * 24).text == source


def test_possessive_object_does_not_change_a_person_headed_subject() -> None:
    source = "Mira leads Sol's team."
    evidence = _subject_evidence(
        source,
        (
            ("Mira", "PROPN", "nsubj", "t2"),
            ("leads", "VERB", "root", None),
            ("Sol", "PROPN", "nmod:poss", "t5"),
            ("'s", "PART", "case", "t3"),
            ("team", "NOUN", "obj", "t2"),
            (".", "PUNCT", "punct", "t2"),
        ),
    )
    draft = _draft(
        source=source,
        subject_text="Mira",
        relation="leads",
        relation_start=5,
        object_literal="Sol's team",
    )

    assert standing_fact_source_hold_reasons(draft, source, linguistic_evidence=evidence) == ()


def test_qualification_binding_distinguishes_equal_wire_inputs() -> None:
    source = "Mira's note records exactly these figures."
    changes = (
        ("Mira's", "records", "these figures"),
        ("Mira's note", "records", "these figures"),
        ("Mira's note", "records exactly", "these figures"),
        ("Mira's note", "records", "these figures."),
    )
    wire_inputs: set[bytes] = set()
    binding_digests: set[str] = set()
    for subject, relation, object_text in changes:
        draft = _draft(
            source=source,
            subject_text=subject,
            relation=relation,
            relation_start=source.index(relation),
            object_literal=object_text,
        )
        excerpt = build_standing_fact_proposition(draft, source, "etg_" + "a" * 24)
        wire_inputs.add(_qualification_task_input(source, excerpt))
        bound = build_standing_fact_candidate_proposition(
            draft, source, {"candidate_amodei": "Actor"}
        )
        binding_digests.add(bound.sha256)
        assert (
            StandingFactCandidateProposition.model_validate_json(bound.model_dump_json()) == bound
        )
        assert isinstance(bound.relation, SourceRange)
        for span, expected in (
            (bound.subject, subject),
            (bound.relation, relation),
            (bound.object, object_text),
        ):
            assert (span.start, span.end, span.text) == (
                source.index(expected),
                source.index(expected) + len(expected),
                expected,
            )
    assert len(wire_inputs) == 1
    assert len(binding_digests) == len(changes)


def test_qualification_binding_keeps_literal_and_actor_roles_distinct() -> None:
    source = "Mira names Sol."
    mira = _candidate(source, start=0, end=4)
    sol = _candidate(source, start=11, end=14)
    bound_roles: list[StandingFactCandidateProposition] = []
    for subject, kind, object_selector in (
        ("c1", StandingFactObjectKind.ENTITY, "c2"),
        ("o1", StandingFactObjectKind.LITERAL, "o3"),
    ):
        draft = build_standing_fact_draft(
            source_segment_id="seg_fixture",
            source_text=source,
            occurrences=source_occurrences(derive_source_copy_view(source)),
            candidates_by_label={"c1": mira, "c2": sol},
            proposal=StandingFactProposal(subject, "o2", kind, object_selector),
            extraction_task_id="ext_fixture",
            model_run_id="mrn_fixture",
        )
        bound_roles.append(
            build_standing_fact_candidate_proposition(
                draft, source, {mira.id: "Actor", sol.id: "Actor"}
            )
        )
    actor, literal = bound_roles
    assert actor.subject == literal.subject and actor.object == literal.object
    assert (actor.subject_kind, actor.object_kind) == ("Actor", "Actor")
    assert (literal.subject_kind, literal.object_kind) == ("literal", "literal")
    assert actor.sha256 != literal.sha256


def test_qualification_binding_rejects_changed_roles_and_unowned_scope() -> None:
    source = "Mira records figures."
    draft = _draft(
        source=source,
        subject_text="Mira",
        relation="records",
        object_literal="figures",
        relation_start=5,
    )
    candidate = build_standing_fact_candidate_proposition(
        draft, source, {"candidate_amodei": "Actor"}
    )
    extended = source + " Nora filed the notes."
    assert (
        build_standing_fact_candidate_proposition(draft, extended, {"candidate_amodei": "Actor"})
        == candidate
    )
    excerpt = build_standing_fact_proposition(draft, source, "etg_" + "a" * 24)
    assert _qualification_task_input(extended, excerpt) != _qualification_task_input(
        source, excerpt
    )
    assert candidate.proposed_scope is None and candidate.verified_scope is None
    assert "speaker" in candidate.open_judgments and "polarity" in candidate.open_judgments
    with pytest.raises(ValueError, match="differs from exact Source"):
        build_standing_fact_candidate_proposition(
            draft, "Nora records figures.", {"candidate_amodei": "Actor"}
        )
    for field in ("proposed_scope", "verified_scope"):
        with pytest.raises(ValueError, match=field):
            StandingFactCandidateProposition.model_validate_json(
                json.dumps({**candidate.model_dump(mode="json"), field: {"polarity": "affirmed"}})
            )
    with pytest.raises(ValueError, match="ordered and disjoint"):
        StandingFactCandidateProposition.model_validate_json(
            json.dumps(
                {**candidate.model_dump(mode="json"), "object": candidate.relation.model_dump()}
            )
        )


def _draft(
    *,
    relation: str,
    object_literal: str,
    source: str | None = None,
    subject_text: str = "Dario Amodei",
    subject_start: int = 0,
    relation_start: int = 13,
    object_start: int | None = None,
) -> StandingFactDraft:
    source = source or f"{subject_text} {relation} {object_literal}."
    resolved_object_start = (
        source.index(object_literal, relation_start + len(relation))
        if object_start is None
        else object_start
    )
    extraction_task_id = "ext_fixture"
    model_run_id = "mrn_fixture"
    parts = (
        "seg_fixture",
        "c1",
        "candidate_amodei",
        subject_text,
        str(subject_start),
        str(subject_start + len(subject_text)),
        relation,
        str(relation_start),
        str(relation_start + len(relation)),
        StandingFactObjectKind.LITERAL.value,
        "o1",
        StandingFactObjectMapping.EXACT_SELECTOR.value,
        object_literal,
        str(resolved_object_start),
        str(resolved_object_start + len(object_literal)),
        "",
        extraction_task_id,
        model_run_id,
    )
    return StandingFactDraft(
        id="sfd_" + hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:24],
        source_segment_id=parts[0],
        subject_label=parts[1],
        subject_candidate_id=parts[2],
        subject_text=subject_text,
        subject_start=subject_start,
        subject_end=subject_start + len(subject_text),
        relation_label=relation,
        relation_start=relation_start,
        relation_end=relation_start + len(relation),
        object_kind=StandingFactObjectKind.LITERAL,
        object_selector="o1",
        object_mapping=StandingFactObjectMapping.EXACT_SELECTOR,
        object_text=object_literal,
        object_start=resolved_object_start,
        object_end=resolved_object_start + len(object_literal),
        extraction_task_id=extraction_task_id,
        model_run_id=model_run_id,
    )


def _candidate(source: str, *, start: int, end: int) -> MentionCandidate:
    text = source[start:end]
    source_digest = hashlib.sha256(source.encode()).hexdigest()
    identifier = (
        "mnc_"
        + hashlib.sha256(
            "\x1f".join(("seg_fixture", source_digest, str(start), str(end), text)).encode()
        ).hexdigest()[:24]
    )
    return MentionCandidate(
        id=identifier,
        source_segment_id="seg_fixture",
        source_text_sha256=source_digest,
        start=start,
        end=end,
        text=text,
        observation_ids=("mob_" + "a" * 24,),
        type_hints=(ContextualKind.PERSON,),
    )


@pytest.mark.parametrize(
    "contrast",
    [
        "eligible",
        "missing",
        "competing",
        "modifier",
        "matrix_scope",
        "embedded_matrix",
        "quote",
        "curly_double_quote",
        "curly_single_quote",
        "guillemets",
        "single_guillemets",
        "unmatched_quote",
        "swapped",
        "ordinary",
    ],
)
def test_overrun_uses_independent_appositive_roles_without_changing_ordinary_claims(
    contrast: str,
) -> None:
    source = "The notice caused Alder, a firm affiliated with Mira, to suspend work."
    marks = {
        "quote": ('"', '"'),
        "curly_double_quote": ("\u201c", "\u201d"),
        "curly_single_quote": ("\u2018", "\u2019"),
        "guillemets": ("\u00ab", "\u00bb"),
        "single_guillemets": ("\u2039", "\u203a"),
        "unmatched_quote": ("\u201c", ""),
    }
    if contrast in marks:
        opening, closing = marks[contrast]
        source = f"{opening}{source}{closing}"
    evidence = _subject_evidence(
        source,
        (
            ("The", "DET", "det", "t2"),
            ("notice", "NOUN", "nsubj", "t3"),
            ("caused", "VERB", "root", None),
            ("Alder", "PROPN", "obj", "t3"),
            (",", "PUNCT", "punct", "t7"),
            ("a", "DET", "det", "t7"),
            ("firm", "NOUN", "appos", "t4"),
            ("affiliated", "VERB", "acl", "t7"),
            ("with", "ADP", "case", "t10"),
            ("Mira", "PROPN", "obl", "t8"),
            (",", "PUNCT", "punct", "t13"),
            ("to", "PART", "mark", "t13"),
            ("suspend", "VERB", "advcl", "t3"),
            ("work", "NOUN", "obj", "t13"),
            (".", "PUNCT", "punct", "t3"),
        ),
    )
    if contrast in {"competing", "modifier"}:
        ending = evidence.tokens[13]
        ending = ending.model_copy(
            update={
                "head_token_id": "t7" if contrast == "competing" else "t8",
                "dependency_relation": "acl" if contrast == "competing" else "advmod",
            }
        )
        evidence = evidence.model_copy(
            update={"tokens": (*evidence.tokens[:13], ending, *evidence.tokens[14:])}
        )
    if contrast in {"matrix_scope", "embedded_matrix"}:
        index = 13 if contrast == "matrix_scope" else 2
        scope = evidence.tokens[index].model_copy(
            update={"head_token_id": "t3", "dependency_relation": "obl"}
            if contrast == "matrix_scope"
            else {"head_token_id": "t13", "dependency_relation": "ccomp"}
        )
        evidence = evidence.model_copy(
            update={"tokens": (*evidence.tokens[:index], scope, *evidence.tokens[index + 1 :])}
        )
    names = ("Mira", "Alder") if contrast == "swapped" else ("Alder", "Mira")
    candidates = {
        f"c{i}": _candidate(source, start=source.index(name), end=source.index(name) + len(name))
        for i, name in enumerate(names, 1)
    }
    occurrences = source_occurrences(derive_source_copy_view(source))
    draft = build_standing_fact_draft(
        source_segment_id=evidence.source_segment_id,
        source_text=source,
        occurrences=occurrences,
        candidates_by_label=candidates,
        proposal=StandingFactProposal(
            "c1",
            "o7-o8" if contrast == "ordinary" else "o7-o9",
            StandingFactObjectKind.ENTITY,
            "c2",
        ),
        extraction_task_id="ext_fixture",
        model_run_id="mrn_fixture",
        linguistic_evidence=None if contrast == "missing" else evidence,
    )
    reasons = standing_fact_source_hold_reasons(draft, source)
    if contrast == "eligible":
        assert reasons == ()
        assert draft.relation_label == "affiliated with"
        hypothesis = build_standing_fact_proposition(draft, source, "etg_" + "b" * 24)
        assert hypothesis.text == "The source describes Alder as affiliated with Mira."
        task = _qualification_task_input(source, hypothesis).decode()
        assert json.dumps(source) in task
        assert json.dumps(hypothesis.text) in task
    elif contrast == "ordinary":
        assert reasons == ()
        assert draft.relation_label == "affiliated with"
        assert (
            build_standing_fact_proposition(draft, source, "etg_" + "b" * 24).text
            == "Alder, a firm affiliated with Mira."
        )
    else:
        assert draft.relation_label == "affiliated with Mira"
        assert StandingFactHoldReason.PROPOSITION_NOT_SOURCE_ORDERED in reasons
