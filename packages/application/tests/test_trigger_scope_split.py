"""Deterministic model-free trigger-scope split contract tests."""

from __future__ import annotations

import hashlib

import pytest
from kotekomi_application import (
    ContextualKind,
    DiscourseRole,
    EventEntityLinguisticEvidence,
    EventEntityLinguisticToken,
    EventTriggerDraft,
    MentionBoundaryStatus,
    Referentiality,
    SourceGroundedEventDraft,
    TriggerScopeHoldReason,
    TriggerScopeSplit,
    TriggerScopeStatus,
    build_extraction_stage_trace,
    build_source_grounded_event_draft,
    split_trigger_scope,
)
from kotekomi_application.event_construction_review import source_bound_reporting_origin
from kotekomi_application.extraction_stage_trace import ExtractionStageStatus
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview, event_trigger_id
from kotekomi_application.hybrid_mention_interpretation import (
    HybridExtractionPreview,
    MentionBoundaryDecision,
    MentionCandidate,
    MentionInterpretation,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_scope_split import inspect_fronted_reporting_scope

_Token = tuple[str, str, str, str, str | None, str]
_Tokens = tuple[_Token, ...]

_FRONTED_SOURCE = "According to Semafor, Trump officials chastised Anthropic's hiring."
_FRONTED_TOKENS: _Tokens = (
    ("According", "accord", "VERB", "advcl", "t7", "s1"),
    ("to", "to", "ADP", "case", "t1", "s1"),
    ("Semafor", "semafor", "PROPN", "obl", "t1", "s1"),
    (",", ",", "PUNCT", "punct", "t7", "s1"),
    ("Trump", "trump", "PROPN", "compound", "t6", "s1"),
    ("officials", "official", "NOUN", "nsubj", "t7", "s1"),
    ("chastised", "chastise", "VERB", "root", None, "s1"),
    ("Anthropic", "anthropic", "PROPN", "poss", "t10", "s1"),
    ("'s", "'s", "PART", "case", "t8", "s1"),
    ("hiring", "hire", "NOUN", "obj", "t7", "s1"),
    (".", ".", "PUNCT", "punct", "t7", "s1"),
)

_COMPLEMENT_SOURCE = "Sacks stated that Anthropic ran a sophisticated regulatory strategy."
_COMPLEMENT_TOKENS: _Tokens = (
    ("Sacks", "sacks", "PROPN", "nsubj", "t2", "s1"),
    ("stated", "state", "VERB", "root", None, "s1"),
    ("that", "that", "SCONJ", "mark", "t5", "s1"),
    ("Anthropic", "anthropic", "PROPN", "nsubj", "t5", "s1"),
    ("ran", "run", "VERB", "ccomp", "t2", "s1"),
    ("a", "a", "DET", "det", "t9", "s1"),
    ("sophisticated", "sophisticated", "ADJ", "amod", "t9", "s1"),
    ("regulatory", "regulatory", "ADJ", "amod", "t9", "s1"),
    ("strategy", "strategy", "NOUN", "obj", "t5", "s1"),
    (".", ".", "PUNCT", "punct", "t2", "s1"),
)

_HELD_SOURCE = "Trump officials chastised Anthropic's hiring."
_HELD_TOKENS: _Tokens = (
    ("Trump", "trump", "PROPN", "compound", "t2", "s1"),
    ("officials", "official", "NOUN", "nsubj", "t3", "s1"),
    ("chastised", "chastise", "VERB", "root", None, "s1"),
    ("Anthropic", "anthropic", "PROPN", "poss", "t6", "s1"),
    ("'s", "'s", "PART", "case", "t4", "s1"),
    ("hiring", "hire", "NOUN", "obj", "t3", "s1"),
    (".", ".", "PUNCT", "punct", "t3", "s1"),
)


def test_fronted_attribution_splits_carrier_and_complement() -> None:
    result = _split(_FRONTED_SOURCE, _FRONTED_TOKENS, "chastised", "chastised")
    assert result.status is TriggerScopeStatus.COMPLETE
    assert result.hold_reason is None
    assert result.reporting_carrier is not None
    assert result.reporting_carrier.text == "According to Semafor"
    assert result.governed_complement is not None
    assert result.governed_complement.text == "Trump officials chastised Anthropic's hiring"


def test_reporting_verb_complement_keeps_stated_content_in_complement() -> None:
    result = _split(_COMPLEMENT_SOURCE, _COMPLEMENT_TOKENS, "ran", "ran")
    assert result.status is TriggerScopeStatus.COMPLETE
    assert result.hold_reason is None
    assert result.reporting_carrier is not None
    assert result.reporting_carrier.text == "Sacks stated"
    assert result.governed_complement is not None
    assert result.governed_complement.text == "Anthropic ran a sophisticated regulatory strategy"


def test_governed_complement_without_reporting_clause_is_held() -> None:
    result = _split(_HELD_SOURCE, _HELD_TOKENS, "chastised", "chastised")
    assert result.status is TriggerScopeStatus.HELD
    assert result.hold_reason is TriggerScopeHoldReason.REPORTING_PREDICATE_MISSING
    assert result.reporting_carrier is None
    assert result.governed_complement is None


def test_held_result_never_merges_partial_parts() -> None:
    result = _split(_HELD_SOURCE, _HELD_TOKENS, "chastised", "chastised")
    assert result.status is TriggerScopeStatus.HELD
    assert result.reporting_carrier is None
    assert result.governed_complement is None


def test_complete_split_emits_both_parts_never_one() -> None:
    result = _split(_FRONTED_SOURCE, _FRONTED_TOKENS, "chastised", "chastised")
    assert result.status is TriggerScopeStatus.COMPLETE
    assert (result.reporting_carrier is None) == (result.governed_complement is None)


def test_split_result_rebuilds_from_same_inputs() -> None:
    first = _split(_FRONTED_SOURCE, _FRONTED_TOKENS, "chastised", "chastised")
    second = _split(_FRONTED_SOURCE, _FRONTED_TOKENS, "chastised", "chastised")
    assert first == second
    assert first.id == second.id


def test_source_digest_drift_fails_fast() -> None:
    trigger, event, evidence = _inputs(_FRONTED_SOURCE, _FRONTED_TOKENS, "chastised", "chastised")
    with pytest.raises(ValueError, match="source digest"):
        split_trigger_scope(
            source_text=_FRONTED_SOURCE + " changed",
            trigger=trigger,
            event=event,
            linguistic_evidence=evidence,
        )


def _split(
    source: str,
    tokens: _Tokens,
    expression: str,
    head: str,
) -> TriggerScopeSplit:
    trigger, event, evidence = _inputs(source, tokens, expression, head)
    return split_trigger_scope(
        source_text=source,
        trigger=trigger,
        event=event,
        linguistic_evidence=evidence,
    )


def _inputs(
    source: str,
    tokens: _Tokens,
    expression: str,
    head: str,
) -> tuple[EventTriggerDraft, SourceGroundedEventDraft, EventEntityLinguisticEvidence]:
    source_segment_id = "seg_trigger_scope_fixture"
    source_digest = hashlib.sha256(source.encode()).hexdigest()
    trigger_start = source.index(expression)
    head_start = trigger_start + expression.index(head)
    trigger_end = trigger_start + len(expression)
    head_end = head_start + len(head)
    trace_id = "xst_" + "a" * 24
    trigger = EventTriggerDraft(
        id=event_trigger_id(
            source_segment_id=source_segment_id,
            source_text_sha256=source_digest,
            start=trigger_start,
            end=trigger_end,
            text=expression,
            head_start=head_start,
            head_end=head_end,
            head_text=head,
            event_type_label="source_grounded",
            extraction_task_id="ext_trigger_scope_fixture",
            model_run_id="mrn_trigger_scope_fixture",
            trace_id=trace_id,
        ),
        source_segment_id=source_segment_id,
        source_text_sha256=source_digest,
        start=trigger_start,
        end=trigger_end,
        text=expression,
        head_start=head_start,
        head_end=head_end,
        head_text=head,
        event_type_label="source_grounded",
        extraction_task_id="ext_trigger_scope_fixture",
        model_run_id="mrn_trigger_scope_fixture",
        trace_id=trace_id,
    )
    event = build_source_grounded_event_draft(
        event_subject_id="esd_" + "b" * 24,
        trigger_id=trigger.id,
        source_segment_id=source_segment_id,
        source_text_sha256=source_digest,
        expression_text=expression,
        head_text=head,
        head_evidence_target_id="etg_" + "c" * 24,
        expression_evidence_target_id="etg_" + "d" * 24,
        support_evidence_target_id="etg_" + "e" * 24,
    )
    evidence = EventEntityLinguisticEvidence(
        trace_id=trace_id,
        source_segment_id=source_segment_id,
        source_text_sha256=source_digest,
        producer_id="stanza:fixture",
        model_id="stanza-en",
        model_version="fixture",
        resource_identity="f" * 64,
        tokens=_tokens(source, tokens),
    )
    return trigger, event, evidence


def _tokens(
    source: str,
    values: _Tokens,
) -> tuple[EventEntityLinguisticToken, ...]:
    cursor = 0
    result: list[EventEntityLinguisticToken] = []
    for ordinal, (text, lemma, pos, relation, head_id, sentence_id) in enumerate(values, start=1):
        start = source.index(text, cursor)
        end = start + len(text)
        cursor = end
        result.append(
            EventEntityLinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id=sentence_id,
                text=text,
                start=start,
                end=end,
                lemma=lemma,
                part_of_speech=pos,
                dependency_relation=relation,
                head_token_id=head_id,
            )
        )
    return tuple(result)


# The retained HP4 shape owns a case-marked proper-name oblique directly.
# This is a read-only review witness, not a new attribution construction route.
_CASE_SOURCE = "[7] According to Gazette, “Nora may not open the depot.”"
_CASE_TOKENS: _Tokens = (
    ("[", "[", "PUNCT", "punct", "t2", "s1"),
    ("7", "7", "NUM", "discourse", "t12", "s1"),
    ("]", "]", "PUNCT", "punct", "t2", "s1"),
    ("According", "accord", "VERB", "case", "t6", "s1"),
    ("to", "to", "ADP", "fixed", "t4", "s1"),
    ("Gazette", "gazette", "PROPN", "obl", "t12", "s1"),
    (",", ",", "PUNCT", "punct", "t12", "s1"),
    ("“", "“", "PUNCT", "punct", "t12", "s1"),
    ("Nora", "nora", "PROPN", "nsubj", "t12", "s1"),
    ("may", "may", "AUX", "aux", "t12", "s1"),
    ("not", "not", "PART", "advmod", "t12", "s1"),
    ("open", "open", "VERB", "root", None, "s1"),
    ("the", "the", "DET", "det", "t14", "s1"),
    ("depot", "depot", "NOUN", "obj", "t12", "s1"),
    (".", ".", "PUNCT", "punct", "t12", "s1"),
    ("”", "”", "PUNCT", "punct", "t12", "s1"),
)


def test_fronted_review_scope_preserves_exact_reported_clause_without_authority() -> None:
    trigger, event, evidence = _inputs(_CASE_SOURCE, _CASE_TOKENS, "open", "open")
    carrier = SourceRange(start=4, end=24, text="According to Gazette")
    first = inspect_fronted_reporting_scope(
        source_text=_CASE_SOURCE,
        trigger=trigger,
        event=event,
        linguistic_evidence=evidence,
        expected_carrier=carrier,
    )
    assert first is not None
    assert first.reporting_origin is not None and first.reporting_origin.text == "Gazette"
    assert first.governed_complement is not None
    assert first.governed_complement.text == "“Nora may not open the depot.”"
    assert first.reporting_carrier is not None and first.reporting_carrier.text == carrier.text
    assert (
        inspect_fronted_reporting_scope(
            source_text=_CASE_SOURCE,
            trigger=trigger,
            event=event,
            linguistic_evidence=evidence,
            expected_carrier=carrier,
        )
        == first
    )
    # Existing attribution construction must not become eligible.
    assert (
        split_trigger_scope(
            source_text=_CASE_SOURCE, trigger=trigger, event=event, linguistic_evidence=evidence
        ).status
        is TriggerScopeStatus.HELD
    )


@pytest.mark.parametrize("case", ("shifted", "foreign", "wrong_head", "competing", "interposed"))
def test_fronted_review_scope_abstains_on_unverified_bindings(case: str) -> None:
    source, tokens = _CASE_SOURCE, list(_CASE_TOKENS)
    carrier = SourceRange(start=4, end=24, text="According to Gazette")
    if case == "shifted":
        carrier = SourceRange(start=5, end=24, text="ccording to Gazette")
    elif case == "foreign":
        carrier = SourceRange(start=4, end=24, text="According to Journal")
    elif case == "wrong_head":
        t = tokens[5]
        tokens[5] = (*t[:4], "t9", t[5])
    elif case == "competing":
        source = _CASE_SOURCE.replace(", “Nora", ", according to Herald, “Nora")
        # Insert the independent case-marked oblique before the clause.
        shifted = [
            (*t[:4], f"t{int(t[4][1:]) + 4}" if t[4] and int(t[4][1:]) >= 8 else t[4], t[5])
            for t in tokens
        ]
        tokens = (
            shifted[:7]
            + [
                ("according", "accord", "VERB", "case", "t10", "s1"),
                ("to", "to", "ADP", "fixed", "t8", "s1"),
                ("Herald", "herald", "PROPN", "obl", "t16", "s1"),
                (",", ",", "PUNCT", "punct", "t16", "s1"),
            ]
            + shifted[7:]
        )
    elif case == "interposed":
        source = "Nora may not, according to Gazette, open the depot."
        tokens = [
            ("Nora", "nora", "PROPN", "nsubj", "t9", "s1"),
            ("may", "may", "AUX", "aux", "t9", "s1"),
            ("not", "not", "PART", "advmod", "t9", "s1"),
            (",", ",", "PUNCT", "punct", "t9", "s1"),
            ("according", "accord", "VERB", "case", "t7", "s1"),
            ("to", "to", "ADP", "fixed", "t5", "s1"),
            ("Gazette", "gazette", "PROPN", "obl", "t9", "s1"),
            (",", ",", "PUNCT", "punct", "t9", "s1"),
            ("open", "open", "VERB", "root", None, "s1"),
            ("the", "the", "DET", "det", "t11", "s1"),
            ("depot", "depot", "NOUN", "obj", "t9", "s1"),
            (".", ".", "PUNCT", "punct", "t9", "s1"),
        ]
        start = source.index("according")
        carrier = SourceRange(start=start, end=start + 20, text="according to Gazette")
    trigger, event, evidence = _inputs(source, tuple(tokens), "open", "open")
    assert (
        inspect_fronted_reporting_scope(
            source_text=source,
            trigger=trigger,
            event=event,
            linguistic_evidence=evidence,
            expected_carrier=carrier,
        )
        is None
    )


@pytest.mark.parametrize(
    "case",
    (
        "verified",
        "wrong_preview",
        "effective_boundary_missing",
        "wrong_role",
        "not_specific",
        "duplicate_interpretation",
        "foreign_candidate",
        "missing_trace",
    ),
)
def test_origin_review_requires_exact_upstream_mention_and_completed_trace(case: str) -> None:
    trigger, event, evidence = _inputs(_CASE_SOURCE, _CASE_TOKENS, "open", "open")
    trace = build_extraction_stage_trace(
        trace_run_id="event_trigger:fixture",
        ordinal=0,
        stage_id="linguistic_analysis",
        stage_version="stanza-en:fixture",
        producer_id=evidence.producer_id,
        source_segment_id=evidence.source_segment_id,
        source_text_sha256=evidence.source_text_sha256,
        configuration={
            "model_id": evidence.model_id,
            "model_version": evidence.model_version,
            "resource_identity": evidence.resource_identity,
        },
        input_payload={"source_copy_text": _CASE_SOURCE},
        output_payload={
            "source_text_sha256": evidence.source_text_sha256,
            "tokens": [item.model_dump(mode="json") for item in evidence.tokens],
        },
        status=ExtractionStageStatus.COMPLETED,
    )
    start = _CASE_SOURCE.index("Gazette")
    end = start + len("Gazette")
    candidate_id = (
        "mnc_"
        + hashlib.sha256(
            chr(31)
            .join(
                (
                    evidence.source_segment_id,
                    evidence.source_text_sha256,
                    str(start),
                    str(end),
                    "Gazette",
                )
            )
            .encode()
        ).hexdigest()[:24]
    )
    candidate = MentionCandidate(
        id=candidate_id,
        source_segment_id=evidence.source_segment_id,
        source_text_sha256=evidence.source_text_sha256,
        start=start,
        end=end,
        text="Gazette",
        observation_ids=("mob_" + "b" * 24,),
        type_hints=(ContextualKind.ORGANIZATION,),
    )
    selected = case != "effective_boundary_missing"
    decision = MentionBoundaryDecision.model_construct(
        id="mbd_" + "c" * 24,
        source_segment_id=candidate.source_segment_id,
        status=MentionBoundaryStatus.RESOLVED if selected else MentionBoundaryStatus.AMBIGUOUS,
        candidate_ids=(candidate_id,),
        selected_candidate_ids=(candidate_id,) if selected else (),
    )
    interpretation = MentionInterpretation.model_construct(
        id="mit_" + "d" * 24,
        candidate_id=candidate_id,
        contextual_kind=ContextualKind.ORGANIZATION,
        discourse_role=DiscourseRole.ACTOR if case == "wrong_role" else DiscourseRole.ORIGIN,
        referentiality=Referentiality.GENERIC_CLASS
        if case == "not_specific"
        else Referentiality.SPECIFIC_ENTITY,
        support_segment_id=candidate.source_segment_id,
    )
    mentions = HybridExtractionPreview.model_construct(
        id="hxp_" + "e" * 24,
        candidates=(candidate.model_copy(update={"source_segment_id": "seg_other"}),)
        if case == "foreign_candidate"
        else (candidate,),
        boundary_decisions=(decision,),
        boundary_adjudications=(),
        interpretations=(
            interpretation,
            interpretation.model_copy(update={"id": "mit_" + "f" * 24}),
        )
        if case == "duplicate_interpretation"
        else (interpretation,),
    )
    triggers = HybridEventTriggerPreview.model_construct(
        mention_preview_id="hxp_" + "0" * 24 if case == "wrong_preview" else mentions.id,
        traces=() if case == "missing_trace" else (trace,),
        triggers=(trigger,),
    )
    # Offsets are translated from the HP4 segment to the containing paragraph.
    result = source_bound_reporting_origin(
        draft=event,
        support_evidence_target_id=event.mention.support_evidence_target_id,
        support=SourceRange(start=100, end=100 + len(_CASE_SOURCE), text=_CASE_SOURCE),
        carrier=SourceRange(start=104, end=124, text="According to Gazette"),
        triggers=triggers,
        mentions=mentions,
    )
    if case == "verified":
        assert result is not None
        assert result.origin == SourceRange(start=100 + start, end=100 + end, text="Gazette")
        assert result.mention_candidate_id == candidate_id
        assert result.mention_interpretation_id == interpretation.id
        assert result.linguistic_trace_id == trace.id
        assert result.identity_status == "unverified"
        assert result.governed_clause.text == "“Nora may not open the depot.”"
    else:
        assert result is None
