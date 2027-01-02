"""A bounded realized main clause needs complete exact Source roles, not a frame."""

from __future__ import annotations

import hashlib

import pytest
from kotekomi_application.direct_source_event import (
    bind_complete_predicate_arguments,
    derive_direct_source_event,
    native_addressed_report_arguments,
    native_auxiliary_presentation_policy,
    native_literal_object_participants,
)
from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticEvidence,
    EventEntityLinguisticToken,
)
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
    with_verified_native_literal_roles,
)
from kotekomi_application.predicate_argument_receipt import (
    PredicateArgumentFrame,
    PredicateArgumentOutput,
    PredicateArgumentReceipt,
    PredicateArgumentRole,
    PredicateRoleInterval,
)
from kotekomi_application.semantic_proposition import DirectSourceEvent
from kotekomi_application.source_ranges import SourceCitationMarker, SourceRange
from kotekomi_application.source_token_windows import source_token_windows
from kotekomi_application.trigger_dependencies import (
    complete_owned_native_literal,
    native_literal_extent_owned,
)


def _sentence(
    specification: tuple[tuple[str, str, str, str, int | None], ...],
) -> tuple[str, tuple[EventEntityLinguisticToken, ...]]:
    words: list[str] = []
    tokens: list[EventEntityLinguisticToken] = []
    end = 0
    for index, (text, lemma, pos, dep, parent) in enumerate(specification, 1):
        start = end + (1 if words and text not in {",", ".", "?"} else 0)
        words.append((" " if start > end else "") + text)
        end = start + len(text)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{index}",
                sentence_id="s1",
                text=text,
                start=start,
                end=end,
                lemma=lemma,
                part_of_speech=pos,
                dependency_relation=dep,
                head_token_id=None if parent is None else f"t{parent}",
            )
        )
    return "".join(words), tuple(tokens)


def _derive(
    specification: tuple[tuple[str, str, str, str, int | None], ...],
    trigger: str,
) -> DirectSourceEvent | None:
    source, tokens = _sentence(specification)
    head = next(token for token in tokens if token.text == trigger)
    return derive_direct_source_event(
        event_id="sge_direct_source_test",
        source_text=source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )


def test_realized_main_clause_keeps_its_entire_source_object_and_time() -> None:
    candidate = _derive(
        (
            ("In", "in", "ADP", "case", 2),
            ("June", "June", "PROPN", "obl", 6),
            ("2024", "2024", "NUM", "nmod:unmarked", 2),
            (",", ",", "PUNCT", "punct", 2),
            ("Mira", "Mira", "PROPN", "nsubj", 6),
            ("published", "publish", "VERB", "root", None),
            ("a", "a", "DET", "det", 8),
            ("report", "report", "NOUN", "obj", 6),
            (".", ".", "PUNCT", "punct", 6),
        ),
        "published",
    )
    assert candidate is not None
    assert candidate.subject.text == "Mira"
    assert candidate.subject_name is not None and candidate.subject_name.text == "Mira"
    assert candidate.predicate.text == "published"
    assert candidate.predicate_label == "publish"
    assert candidate.object.text == "a report"
    assert candidate.time is not None and candidate.time.text == "In June 2024"
    assert candidate.statement.text == "In June 2024, Mira published a report"


def test_direct_organization_without_time_is_source_bound() -> None:
    candidate = _derive(
        (
            ("Beacon", "Beacon", "PROPN", "nsubj", 2),
            ("opened", "open", "VERB", "root", None),
            ("the", "the", "DET", "det", 4),
            ("depot", "depot", "NOUN", "obj", 2),
            (".", ".", "PUNCT", "punct", 2),
        ),
        "opened",
    )
    assert candidate is not None
    assert candidate.statement.text == "Beacon opened the depot"
    assert candidate.time is None


@pytest.mark.parametrize(
    ("aux", "dep"), [("would", "aux"), ("not", "advmod"), ("allegedly", "advmod")]
)
def test_unresolved_scope_is_not_promoted(aux: str, dep: str) -> None:
    assert (
        _derive(
            (
                ("Beacon", "Beacon", "PROPN", "nsubj", 3),
                (aux, aux, "AUX" if dep == "aux" else "ADV", dep, 3),
                ("opened", "open", "VERB", "root", None),
                ("the", "the", "DET", "det", 5),
                ("depot", "depot", "NOUN", "obj", 3),
                (".", ".", "PUNCT", "punct", 3),
            ),
            "opened",
        )
        is None
    )


def test_unrepresented_oblique_is_not_dropped() -> None:
    assert (
        _derive(
            (
                ("Beacon", "Beacon", "PROPN", "nsubj", 2),
                ("opened", "open", "VERB", "root", None),
                ("a", "a", "DET", "det", 4),
                ("depot", "depot", "NOUN", "obj", 2),
                ("in", "in", "ADP", "case", 6),
                ("Riverton", "Riverton", "PROPN", "obl", 2),
                (".", ".", "PUNCT", "punct", 2),
            ),
            "opened",
        )
        is None
    )


def test_embedded_action_is_not_a_realized_main_clause() -> None:
    assert (
        _derive(
            (
                ("Mira", "Mira", "PROPN", "nsubj", 2),
                ("promised", "promise", "VERB", "root", None),
                ("to", "to", "PART", "mark", 4),
                ("open", "open", "VERB", "xcomp", 2),
                ("a", "a", "DET", "det", 6),
                ("depot", "depot", "NOUN", "obj", 4),
                (".", ".", "PUNCT", "punct", 2),
            ),
            "open",
        )
        is None
    )


@pytest.mark.parametrize(("name", "pos"), [("judge", "NOUN"), ("CEO", "NOUN"), ("She", "PRON")])
def test_common_role_or_pronoun_is_not_named_subject_authority(name: str, pos: str) -> None:
    assert (
        _derive(
            (
                (name, name.casefold(), pos, "nsubj", 2),
                ("opened", "open", "VERB", "root", None),
                ("the", "the", "DET", "det", 4),
                ("depot", "depot", "NOUN", "obj", 2),
                (".", ".", "PUNCT", "punct", 2),
            ),
            "opened",
        )
        is None
    )


def _native_receipt(
    source: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    roles: tuple[tuple[str, int, int], ...],
    *additional_frames: tuple[tuple[str, int, int], ...],
) -> PredicateArgumentReceipt:
    (window,) = (w for w in source_token_windows(source, tokens) if w.tokens[0].sentence_id == "s1")
    aligned = window.bind_echo(window.token_texts)
    raw = PredicateArgumentOutput(
        token_echo=window.token_texts,
        frames=tuple(
            tuple(
                PredicateRoleInterval(label=label, start=start, end=end)
                for label, start, end in frame
            )
            for frame in (roles, *additional_frames)
        ),
    )
    mapped = tuple(
        tuple(aligned.project_role(label, start, end) for label, start, end in frame)
        for frame in (roles, *additional_frames)
    )
    return PredicateArgumentReceipt(
        parent_preview_id="fixture",
        parent_preview_sha256="a" * 64,
        linguistic_trace_id="xst_" + "b" * 24,
        source_segment_id="fixture",
        source_text_sha256=window.source_text_sha256,
        sentence_id="s1",
        model_fingerprint="c" * 64,
        raw_result=raw,
        raw_result_sha256=hashlib.sha256(raw.model_dump_json().encode()).hexdigest(),
        frames=tuple(
            PredicateArgumentFrame(
                status="complete",
                roles=tuple(
                    PredicateArgumentRole(
                        label=r.label, source_range=r.source_range, token_ids=r.token_ids
                    )
                    for r in frame
                ),
            )
            for frame in mapped
        ),
    )


@pytest.mark.parametrize(
    "adverse",
    [
        None,
        "wrong_subject",
        "ambiguous_subject",
        "missing_object",
        "gap",
        "passive",
        "negated",
        "open_quote",
        "outside_quote",
    ],
)
def test_native_literal_binding_uses_exact_named_occurrence_and_preserves_roles(
    adverse: str | None,
) -> None:
    specification = (
        ("Director", "director", "NOUN", "nmod:desc", 2),
        ("Mira", "Mira", "PROPN", "nsubj:pass" if adverse == "passive" else "nsubj", 4),
        ("publicly", "publicly", "ADV", "advmod", 4),
        ("described", "describe", "VERB", "root", None),
        ("the", "the", "DET", "det", 6),
        ("proposal", "proposal", "NOUN", "obj", 4),
        ("as", "as", "ADP", "case", 9),
        ('"', '"', "PUNCT", "punct", 9),
        ("urgent", "urgent", "ADJ", "xcomp", 4),
        ('"', '"', "PUNCT", "punct", 9),
    )
    if adverse == "open_quote":
        specification = specification[:-1]
    source, tokens = _sentence(specification)
    if adverse == "outside_quote":
        start = len(source) + 1
        source += ' "'
        tokens += (
            EventEntityLinguisticToken(
                token_id="t11",
                sentence_id="s2",
                text='"',
                start=start,
                end=start + 1,
                lemma='"',
                part_of_speech="PUNCT",
                dependency_relation="punct",
                head_token_id=None,
            ),
        )
    role_label = "ARGM-NEG" if adverse == "negated" else "ARGM-MNR"
    roles = (
        ("ARG1", 0, 2),
        (role_label, 2, 3),
        ("PRED", 3, 4),
        ("ARG2", 4, 6),
        ("ARG2", 7 if adverse == "gap" else 6, 9),
    )
    if adverse == "missing_object":
        roles = roles[:3]
    receipt = _native_receipt(source, tokens, roles)
    name = SourceRange(start=tokens[1].start, end=tokens[1].end, text=tokens[1].text)
    names = (name,)
    if adverse == "wrong_subject":
        names = (SourceRange(start=tokens[5].start, end=tokens[5].end, text=tokens[5].text),)
    if adverse == "ambiguous_subject":
        names = (
            *names,
            SourceRange(
                start=tokens[0].start,
                end=tokens[1].end,
                text=source[tokens[0].start : tokens[1].end],
            ),
        )
    result = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(tokens[3].start, tokens[3].end),
        named_subjects=names,
    )
    if adverse is not None:
        assert result is None
    else:
        assert result is not None and result.subject_name == name
        assert result.manner is not None and result.manner.text == "publicly"
        assert result.object.text == source[tokens[4].start : tokens[9].end]
        assert result.statement.text == source


@pytest.mark.parametrize("case", ("separate", "wrong_attachment", "wrong_interval", "legacy"))
def test_native_predicate_local_context_keeps_distinct_outer_time(case: str) -> None:
    source, tokens = _sentence(
        (
            ("By", "by", "ADP", "case", 2),
            ("March", "March", "PROPN", "obl", 8),
            ("2024", "2024", "NUM", "nmod:unmarked", 2),
            (",", ",", "PUNCT", "punct", 2),
            ("Mira", "Mira", "PROPN", "nsubj", 8),
            ("had", "have", "AUX", "aux", 8),
            ("already", "already", "ADV", "advmod", 10 if case == "wrong_attachment" else 8),
            ("published", "publish", "VERB", "root", None),
            ("the", "the", "DET", "det", 10),
            ("note", "note", "NOUN", "obj", 8),
            (".", ".", "PUNCT", "punct", 8),
        )
    )
    roles = (
        ("ARGM-TMP", 0, 3),
        ("ARG0", 4, 5),
        ("ARGM-TMP", 5 if case == "wrong_interval" else 6, 6 if case == "wrong_interval" else 7),
        ("PRED", 7, 8),
        ("ARG1", 8, 10),
    )
    receipt = _native_receipt(source, tokens, roles)
    subject = tokens[4]
    bound = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(tokens[7].start, tokens[7].end),
        named_subjects=(SourceRange(start=subject.start, end=subject.end, text=subject.text),),
        carry_source_context=True,
        carry_source_bound_time=True,
        carry_predicate_context=case != "legacy",
    )
    if case != "separate":
        assert bound is None
        return
    assert bound is not None and bound.time is not None
    assert bound.time.text == "By March 2024"
    assert bound.predicate_expression.text == "had already published"
    assert [(r.label, r.source_range.text) for r in bound.predicate_context_roles] == [
        ("ARGM-TMP", "already")
    ]
    assert bound.object.text == "the note"
    assert bound.statement.text == source[:-1]


@pytest.mark.parametrize("case", ("actual", "modal", "negated", "passive", "foreign", "legacy"))
def test_native_auxiliary_context_is_exact_evidence_not_a_realization_decision(case: str) -> None:
    extra = int(case == "negated")
    head_index = 4 + extra
    specification = (
        ("Mira", "Mira", "PROPN", "nsubj:pass" if case == "passive" else "nsubj", head_index),
        (
            "would" if case == "modal" else "has",
            "would" if case == "modal" else "have",
            "AUX",
            "aux:pass" if case == "passive" else "aux",
            1 if case == "foreign" else head_index,
        ),
        *((("not", "not", "ADV", "advmod", head_index),) if extra else ()),
        ("publicly", "publicly", "ADV", "advmod", head_index),
        ("praised", "praise", "VERB", "root", None),
        ("the", "the", "DET", "det", head_index + 2),
        ("plan", "plan", "NOUN", "obj", head_index),
    )
    source, tokens = _sentence(specification)
    roles = (
        ("ARG0", 0, 1),
        ("ARGM-MNR", 2 + extra, 3 + extra),
        ("PRED", 3 + extra, 4 + extra),
        ("ARG1", 4 + extra, 6 + extra),
    )
    receipt = _native_receipt(source, tokens, roles)
    name = SourceRange(start=tokens[0].start, end=tokens[0].end, text=tokens[0].text)
    head = tokens[head_index - 1]
    value = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
        named_subjects=(name,),
        carry_source_context=case != "legacy",
    )
    if case not in ("actual", "modal"):
        assert value is None
        return
    assert value is not None and value.statement.text == source
    assert value.predicate_auxiliaries == (
        SourceRange(start=tokens[1].start, end=tokens[1].end, text=tokens[1].text),
    )
    assert DirectSourceEvent.model_validate_json(value.model_dump_json()) == value
    assert value.manner is not None
    # Geometry alone (legacy or modal) is never realization proof. Only
    # the explicit native finite indicative HAVE and participle permit
    # the independent presentation and source-support tasks.
    native = tuple(
        token.model_copy(
            update={
                "xpos": "VBZ" if case == "actual" else "MD",
                "ud_features": "Mood=Ind|Tense=Pres|VerbForm=Fin",
            }
        )
        if token == tokens[1]
        else token.model_copy(
            update={
                "xpos": "VBN",
                "ud_features": "Tense=Past|VerbForm=Part",
            }
        )
        if token == head
        else token
        for token in tokens
    )
    evidence = EventEntityLinguisticEvidence(
        trace_id="xst_" + "a" * 24,
        source_segment_id="segment_source",
        source_text_sha256=hashlib.sha256(source.encode()).hexdigest(),
        producer_id="fixture",
        model_id="fixture",
        model_version="1",
        resource_identity="a" * 64,
        native_metadata_policy="linguistic_native_metadata_v1",
        tokens=native,
    )
    policy = native_auxiliary_presentation_policy(value, evidence)
    assert (policy is not None) == (case == "actual")
    assert (
        native_auxiliary_presentation_policy(
            value, evidence.model_copy(update={"native_metadata_policy": None})
        )
        is None
    )
    if case == "actual":
        # Conflicting or incomplete morphology cannot be used even though
        # the exact ordinary roles, text and head geometry still bind.
        for changed in (
            {"ud_features": "Mood=Ind|Mood=Cnd|Tense=Pres|VerbForm=Fin"},
            {"ud_features": "Mood=Ind|VerbForm=Fin"},
            {"xpos": "MD"},
            {"head_token_id": "t1"},
        ):
            forged_tokens = tuple(
                token.model_copy(update=changed) if token == native[1] else token
                for token in native
            )
            assert (
                native_auxiliary_presentation_policy(
                    value, evidence.model_copy(update={"tokens": forged_tokens})
                )
                is None
            )
    # A source range cannot be retagged to overlap the manner.
    forged = value.model_copy(update={"predicate_auxiliaries": (value.manner,)})
    with pytest.raises(ValueError, match="Direct Source Event ranges disagree"):
        DirectSourceEvent.model_validate_json(forged.model_dump_json())


def test_native_citation_accounts_for_only_verified_whole_unrepresented_tokens() -> None:
    source, tokens = _sentence(
        (
            ("Beacon", "Beacon", "PROPN", "nsubj", 2),
            ("opened", "open", "VERB", "root", None),
            ("the", "the", "DET", "det", 4),
            ("depot", "depot", "NOUN", "obj", 2),
            ("[1]", "[1]", "NUM", "discourse", 2),
            (".", ".", "PUNCT", "punct", 2),
        )
    )
    receipt = _native_receipt(source, tokens, (("ARG0", 0, 1), ("PRED", 1, 2), ("ARG1", 2, 4)))
    name, head, marker_token = tokens[0], tokens[1], tokens[4]
    marker = SourceCitationMarker(
        reference_id="drf_fixture_0001",
        reference_sha256="a" * 64,
        source_range=SourceRange(
            start=marker_token.start, end=marker_token.end, text=marker_token.text
        ),
    )

    def bind(
        markers: tuple[SourceCitationMarker, ...] = (),
        role_receipt: PredicateArgumentReceipt = receipt,
    ) -> DirectSourceEvent | None:
        return bind_complete_predicate_arguments(
            receipt=role_receipt,
            source_text=source,
            tokens=tokens,
            trigger_span=(head.start, head.end),
            named_subjects=(SourceRange(start=name.start, end=name.end, text=name.text),),
            carry_source_context=True,
            citation_markers=markers,
        )

    assert bind() is None
    bound = bind((marker,))
    assert bound is not None and bound.statement.text == "Beacon opened the depot"
    assert (
        bound.citation_markers == (marker,)
        and source[marker.source_range.start : marker.source_range.end] == "[1]"
    )
    # A partial token, even with matching text, is not an accounted source marker.
    partial = marker.model_copy(
        update={
            "source_range": SourceRange(
                start=marker_token.start + 1, end=marker_token.end - 1, text="1"
            )
        }
    )
    assert bind((partial,)) is None
    forged = marker.model_copy(
        update={
            "source_range": SourceRange(start=marker_token.start, end=marker_token.end, text="[9]")
        }
    )
    with pytest.raises(ValueError, match="Citation marker text differs"):
        bind((forged,))
    # If the native object already literally includes that marker, never strip it.
    literal_receipt = _native_receipt(
        source, tokens, (("ARG0", 0, 1), ("PRED", 1, 2), ("ARG1", 2, 5))
    )
    literal = bind((marker,), literal_receipt)
    assert (
        literal is not None
        and literal.object.text == "the depot [1]"
        and not literal.citation_markers
    )
    # A citation-only uncovered complement must not become a guessed object.
    no_object_source, no_object_tokens = _sentence(
        (
            ("Beacon", "Beacon", "PROPN", "nsubj", 2),
            ("opened", "open", "VERB", "root", None),
            ("[1]", "[1]", "NUM", "discourse", 2),
            (".", ".", "PUNCT", "punct", 2),
        )
    )
    citation = no_object_tokens[2]
    no_object_marker = marker.model_copy(
        update={
            "source_range": SourceRange(start=citation.start, end=citation.end, text=citation.text)
        }
    )
    assert (
        bind_complete_predicate_arguments(
            receipt=_native_receipt(
                no_object_source, no_object_tokens, (("ARG0", 0, 1), ("PRED", 1, 2))
            ),
            source_text=no_object_source,
            tokens=no_object_tokens,
            trigger_span=(no_object_tokens[1].start, no_object_tokens[1].end),
            named_subjects=(SourceRange(start=0, end=6, text="Beacon"),),
            missing_object_candidate=True,
            citation_markers=(no_object_marker,),
            carry_source_context=True,
        )
        is None
    )


@pytest.mark.parametrize("case", ("conditional", "nested", "passive"))
def test_nonactual_scope_or_patient_does_not_become_perfect_actor(case: str) -> None:
    if case == "conditional":
        specification = (
            ("If", "if", "SCONJ", "mark", 4),
            ("Mira", "Mira", "PROPN", "nsubj", 4),
            ("has", "have", "AUX", "aux", 4),
            ("praised", "praise", "VERB", "root", None),
            ("the", "the", "DET", "det", 6),
            ("plan", "plan", "NOUN", "obj", 4),
        )
        roles = (("ARG0", 0, 2), ("PRED", 3, 4), ("ARG1", 4, 6))
        name_index, aux_index, head_index = 1, 2, 3
    elif case == "nested":
        specification = (
            ("Nora", "Nora", "PROPN", "nsubj", 2),
            ("said", "say", "VERB", "root", None),
            ("Mira", "Mira", "PROPN", "nsubj", 5),
            ("has", "have", "AUX", "aux", 5),
            ("praised", "praise", "VERB", "ccomp", 2),
            ("the", "the", "DET", "det", 7),
            ("plan", "plan", "NOUN", "obj", 5),
        )
        roles = (("ARG0", 2, 3), ("PRED", 4, 5), ("ARG1", 5, 7))
        name_index, aux_index, head_index = 2, 3, 4
    else:
        specification = (
            ("Mira", "Mira", "PROPN", "nsubj:pass", 4),
            ("has", "have", "AUX", "aux", 4),
            ("been", "be", "AUX", "aux:pass", 4),
            ("praised", "praise", "VERB", "root", None),
            ("by", "by", "ADP", "case", 6),
            ("staff", "staff", "NOUN", "obl:agent", 4),
        )
        roles = (("ARG1", 0, 1), ("PRED", 3, 4), ("ARG0", 4, 6))
        name_index, aux_index, head_index = 0, 1, 3
    source, tokens = _sentence(specification)
    receipt = _native_receipt(source, tokens, roles)
    name, head = tokens[name_index], tokens[head_index]
    bound = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
        named_subjects=(SourceRange(start=name.start, end=name.end, text=name.text),),
        carry_source_context=True,
    )
    if case != "conditional":
        assert bound is None
        return
    # Even a hostile source provider folding the conditional marker into a
    # named subject cannot turn this fragment's perfect into an actual event.
    assert bound is not None
    native = tuple(
        token.model_copy(update={"xpos": "VBZ", "ud_features": "Mood=Ind|Tense=Pres|VerbForm=Fin"})
        if index == aux_index
        else token.model_copy(update={"xpos": "VBN", "ud_features": "Tense=Past|VerbForm=Part"})
        if index == head_index
        else token
        for index, token in enumerate(tokens)
    )
    evidence = EventEntityLinguisticEvidence(
        trace_id="xst_" + "b" * 24,
        source_segment_id="segment_scope",
        source_text_sha256=hashlib.sha256(source.encode()).hexdigest(),
        producer_id="fixture",
        model_id="fixture",
        model_version="1",
        resource_identity="b" * 64,
        native_metadata_policy="linguistic_native_metadata_v1",
        tokens=native,
    )
    assert native_auxiliary_presentation_policy(bound, evidence) is None


@pytest.mark.parametrize(
    "case", ("outer", "swapped", "partial", "no_temporal_role", "nested_predicate")
)
def test_native_bound_time_preserves_outer_announcement_and_nested_projected_scope(
    case: str,
) -> None:
    source, tokens = _sentence(
        (
            ("The", "the", "DET", "det", 3),
            ("following", "follow", "ADJ", "amod", 3),
            ("month", "month", "NOUN", "obl:unmarked", 7),
            (",", ",", "PUNCT", "punct", 3),
            ("the", "the", "DET", "det", 6),
            ("board", "board", "NOUN", "nsubj", 7),
            ("announced", "announce", "VERB", "root", None),
            ("it", "it", "PRON", "nsubj", 10),
            ("would", "would", "AUX", "aux", 10),
            ("open", "open", "VERB", "ccomp", 7),
            ("the", "the", "DET", "det", 12),
            ("center", "center", "NOUN", "obj", 10),
            ("in", "in", "ADP", "case", 14),
            ("June", "June", "PROPN", "obl", 10),
            (".", ".", "PUNCT", "punct", 7),
        )
    )
    assert source == "The following month, the board announced it would open the center in June."
    roles = (("ARG0", 4, 6), ("PRED", 6, 7), ("ARG1", 7, 14), ("ARGM-TMP", 0, 3))
    if case == "swapped":
        roles = (("ARG0", 4, 6), ("PRED", 6, 7), ("ARG1", 7, 12), ("ARGM-TMP", 12, 14))
    elif case == "partial":
        roles = (("ARG0", 4, 6), ("PRED", 6, 7), ("ARG1", 7, 14), ("ARGM-TMP", 1, 3))
    elif case == "no_temporal_role":
        roles = roles[:-1]
    elif case == "nested_predicate":
        roles = (("ARG0", 7, 8), ("PRED", 9, 10), ("ARG1", 10, 12), ("ARGM-TMP", 12, 14))
    receipt = _native_receipt(source, tokens, roles)
    head = tokens[9] if case == "nested_predicate" else tokens[6]
    subject = tokens[7] if case == "nested_predicate" else tokens[5]
    bound = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
        named_subjects=(SourceRange(start=subject.start, end=subject.end, text=subject.text),),
        carry_source_context=True,
        carry_source_bound_time=True,
    )
    if case != "outer":
        assert bound is None
        return
    assert bound is not None and bound.time is not None
    assert bound.time.text == "The following month"
    assert bound.time_attachment_token_id == "t3"
    assert bound.object.text == "it would open the center in June"
    assert bound.statement.text == source[:-1]
    legacy = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
        named_subjects=(SourceRange(start=subject.start, end=subject.end, text=subject.text),),
        carry_source_context=True,
    )
    assert legacy is not None and legacy.time == bound.time
    assert legacy.time_attachment_token_id is None


@pytest.mark.parametrize(
    "case",
    (
        "complete",
        "nonreport",
        "nested_recipient",
        "swapped_core",
        "partial_recipient",
        "competing_frame",
        "wrong_modal",
        "wrong_time",
        "no_inner_frame",
    ),
)
def test_qualified_report_subroles_require_exact_native_and_parser_agreement(case: str) -> None:
    # Independent source with a multi-token recipient and a prospective inner clause.
    specification = (
        ("Mira", "Mira", "PROPN", "nsubj", 2),
        ("taught", "teach", "VERB", "root", None)
        if case == "nonreport"
        else ("told", "tell", "VERB", "root", None),
        ("Harbor", "Harbor", "PROPN", "compound", 4),
        ("News", "News", "PROPN", "iobj", 8 if case == "nested_recipient" else 2),
        ("that", "that", "SCONJ", "mark", 8),
        ("it", "it", "PRON", "nsubj", 8),
        ("might", "might", "AUX", "aux", 8),
        ("open", "open", "VERB", "ccomp", 2),
        ("a", "a", "DET", "det", 10),
        ("clinic", "clinic", "NOUN", "obj", 8),
        ("in", "in", "ADP", "case", 12),
        ("May", "May", "PROPN", "obl:tmod", 8),
        (".", ".", "PUNCT", "punct", 2),
    )
    source, tokens = _sentence(specification)
    roles = (("ARG0", 0, 1), ("PRED", 1, 2), ("ARG2", 2, 4), ("ARG1", 4, 12))
    if case == "swapped_core":
        roles = (("ARG0", 0, 1), ("PRED", 1, 2), ("ARG1", 2, 4), ("ARG2", 4, 12))
    if case == "partial_recipient":
        roles = (
            ("ARG0", 0, 1),
            ("PRED", 1, 2),
            ("ARG1", 2, 3),
            ("ARG2", 3, 4),
            ("ARG1", 4, 12),
        )
    inner = (
        ("ARG0", 5, 6),
        ("ARGM-MOD", 5, 6) if case == "wrong_modal" else ("ARGM-MOD", 6, 7),
        ("PRED", 7, 8),
        ("ARG1", 8, 10),
        ("ARGM-TMP", 8, 10) if case == "wrong_time" else ("ARGM-TMP", 10, 12),
    )
    receipt = _native_receipt(
        source, tokens, roles, *(() if case == "no_inner_frame" else (inner,))
    )
    subject, head = tokens[:2]
    bound = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
        named_subjects=(SourceRange(start=subject.start, end=subject.end, text=subject.text),),
        carry_source_context=True,
    )
    assert bound is not None  # The old exact literal proposition still qualifies for review.
    assert bound.object.text == "Harbor News that it might open a clinic in May"
    if case == "competing_frame":
        receipt = _native_receipt(source, tokens, roles, roles, inner)
    report = native_addressed_report_arguments(
        bound=bound, receipt=receipt, source_text=source, tokens=tokens
    )
    if case in {
        "nonreport",
        "nested_recipient",
        "swapped_core",
        "partial_recipient",
        "competing_frame",
    }:
        assert report is None
        return
    assert report is not None
    assert report.recipient.text == "Harbor News"
    assert report.content.text == "that it might open a clinic in May"
    assert report.content_predicate.text == "open"
    assert (report.modality_expression.text if report.modality_expression else None) == (
        None if case in {"wrong_modal", "no_inner_frame"} else "might"
    )
    assert (report.time_expression.text if report.time_expression else None) == (
        None if case in {"wrong_time", "no_inner_frame"} else "in May"
    )
    for span in (report.recipient, report.content, report.content_predicate):
        assert source[span.start : span.end] == span.text
    assert bound.time is None and bound.statement.text == source[:-1]


@pytest.mark.parametrize(
    "case",
    ("exact", "nested", "uncoordinated", "foreign_role", "ambiguous", "partial", "alternative"),
)
def test_native_literal_object_participants_require_exact_core_role_and_direct_attachment(
    case: str,
) -> None:
    source, tokens = _sentence(
        (
            ("Mira", "Mira", "PROPN", "nsubj", 2),
            ("collaborated", "collaborate", "VERB", "root", None),
            ("with", "with", "ADP", "case", 4),
            ("Atlas", "Atlas", "PROPN", "obl", 2),
            ("or", "or", "CCONJ", "cc", 7)
            if case == "alternative"
            else ("and", "and", "CCONJ", "cc", 7),
            ("Harbor", "Harbor", "PROPN", "compound", 7),
            ("Labs", "Labs", "PROPN", "conj", 4),
            (",", ",", "PUNCT", "punct", 9),
            ("teams", "team", "NOUN", "conj", 4),
            ("that", "that", "PRON", "nsubj", 11),
            ("funded", "fund", "VERB", "acl:relcl", 9),
            ("Cedar", "Cedar", "PROPN", "compound", 13),
            ("project", "project", "NOUN", "obj", 11),
            (".", ".", "PUNCT", "punct", 2),
        )
    )

    def span(start: int, end: int) -> SourceRange:
        a, b = tokens[start - 1].start, tokens[end - 1].end
        return SourceRange(start=a, end=b, text=source[a:b])

    receipt = _native_receipt(
        source, tokens, (("ARG0", 0, 1), ("PRED", 1, 2), ("ARG2", 2, 9), ("ARG2", 9, 13))
    )
    bound = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(tokens[1].start, tokens[1].end),
        named_subjects=(span(1, 1),),
        carry_source_context=True,
    )
    assert bound is not None
    assert bound.object.text == (
        "with Atlas or Harbor Labs, teams that funded Cedar project"
        if case == "alternative"
        else "with Atlas and Harbor Labs, teams that funded Cedar project"
    )
    names = (span(1, 1), span(4, 4), span(6, 7), span(12, 12))
    if case == "nested":
        tokens = (*tokens[:6], tokens[6].model_copy(update={"head_token_id": "t11"}), *tokens[7:])
    if case == "uncoordinated":
        tokens = (*tokens[:4], tokens[4].model_copy(update={"head_token_id": "t9"}), *tokens[5:])
    if case == "foreign_role":
        receipt = _native_receipt(
            source, tokens, (("ARG0", 0, 1), ("PRED", 1, 2), ("ARGM-LOC", 2, 9), ("ARG2", 9, 13))
        )
    if case == "ambiguous":
        names = (*names, span(7, 7))
    if case == "partial":
        names = (span(1, 1), span(4, 4), span(7, 7), span(12, 12))
    actual = native_literal_object_participants(
        bound=bound,
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        named_occurrences=names,
    )
    expected = (
        ()
        if case in {"foreign_role", "alternative"}
        else ("Atlas", "Harbor Labs")
        if case == "exact"
        else ("Atlas",)
    )
    assert tuple(item.text for item in actual) == expected


@pytest.mark.parametrize("second_connector", ("and", "or"))
def test_native_literal_object_participants_inspect_entire_coordinate_component(
    second_connector: str,
) -> None:
    source, tokens = _sentence(
        (
            ("Mira", "Mira", "PROPN", "nsubj", 2),
            ("collaborated", "collaborate", "VERB", "root", None),
            ("with", "with", "ADP", "case", 4),
            ("Atlas", "Atlas", "PROPN", "obl", 2),
            ("and", "and", "CCONJ", "cc", 6),
            ("Harbor", "Harbor", "PROPN", "conj", 4),
            (second_connector, second_connector, "CCONJ", "cc", 8),
            ("Cedar", "Cedar", "PROPN", "conj", 6),
            (".", ".", "PUNCT", "punct", 2),
        )
    )

    def span(index: int) -> SourceRange:
        token = tokens[index - 1]
        return SourceRange(start=token.start, end=token.end, text=token.text)

    receipt = _native_receipt(source, tokens, (("ARG0", 0, 1), ("PRED", 1, 2), ("ARG2", 2, 8)))
    bound = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(tokens[1].start, tokens[1].end),
        named_subjects=(span(1),),
        carry_source_context=True,
    )
    assert bound is not None
    assert bound.object.text == f"with Atlas and Harbor {second_connector} Cedar"
    assert tuple(
        p.text
        for p in native_literal_object_participants(
            bound=bound,
            receipt=receipt,
            source_text=source,
            tokens=tokens,
            named_occurrences=(span(1), span(4), span(6), span(8)),
        )
    ) == (("Atlas", "Harbor", "Cedar") if second_connector == "and" else ())


@pytest.mark.parametrize(
    "prefix,pos,dependency",
    (("The", "DET", "det"), ("Captain", "PROPN", "nmod:desc")),
)
def test_native_subject_uses_independently_admitted_complete_nested_name(
    prefix: str,
    pos: str,
    dependency: str,
) -> None:
    source, tokens = _sentence(
        (
            (prefix, prefix, pos, dependency, 2),
            ("Mira", "Mira", "PROPN", "nsubj", 4),
            ("Vale", "Vale", "PROPN", "flat", 2),
            ("established", "establish", "VERB", "root", None),
            ("a", "a", "DET", "det", 6),
            ("plan", "plan", "NOUN", "obj", 4),
            (".", ".", "PUNCT", "punct", 4),
        )
    )

    def span(first: int, last: int) -> SourceRange:
        start, end = tokens[first - 1].start, tokens[last - 1].end
        return SourceRange(start=start, end=end, text=source[start:end])

    receipt = _native_receipt(source, tokens, (("ARG0", 0, 3), ("PRED", 3, 4), ("ARG1", 4, 6)))
    whole, name = span(1, 3), span(2, 3)

    def bind(groups: tuple[tuple[SourceRange, ...], ...] = ()):
        return bind_complete_predicate_arguments(
            receipt=receipt,
            source_text=source,
            tokens=tokens,
            trigger_span=(tokens[3].start, tokens[3].end),
            named_subjects=(whole, name),
            carry_source_context=True,
            compatible_nested_names=groups,
        )

    assert bind() is None
    assert bind(((whole,), (name,))) is None
    bound = bind(((whole, name),))
    assert bound is not None
    assert bound.subject == whole
    assert bound.subject_name == name
    assert bound.object.text == "a plan"
    # A lexical name component or a foreign dependency is not a removable descriptor.
    for changed_prefix in (
        tokens[0].model_copy(update={"part_of_speech": "PROPN", "dependency_relation": "compound"}),
        tokens[0].model_copy(update={"head_token_id": tokens[3].token_id}),
    ):
        changed = (changed_prefix, *tokens[1:])
        assert (
            bind_complete_predicate_arguments(
                receipt=receipt,
                source_text=source,
                tokens=changed,
                trigger_span=(tokens[3].start, tokens[3].end),
                named_subjects=(whole, name),
                compatible_nested_names=((whole, name),),
                carry_source_context=True,
            )
            is None
        )


@pytest.mark.parametrize("unrelated", (False, True))
def test_native_literal_extent_uses_existing_complement_not_unrelated_clause(
    unrelated: bool,
) -> None:
    # Both full intervals begin with the very same reviewed short object.
    # Only the first remains under that object's retained dependency head.
    prefix = (
        ("Mira", "Mira", "PROPN", "nsubj", 2),
        ("described", "describe", "VERB", "root", None),
        ("a", "a", "DET", "det", 4),
        ("plan", "plan", "NOUN", "obj", 2),
    )
    suffix = (
        (
            (",", ",", "PUNCT", "punct", 7),
            ("and", "and", "CCONJ", "cc", 7),
            ("approved", "approve", "VERB", "conj", 2),
            ("a", "a", "DET", "det", 9),
            ("budget", "budget", "NOUN", "obj", 7),
        )
        if unrelated
        else (
            (",", ",", "PUNCT", "punct", 7),
            ("a", "a", "DET", "det", 7),
            ("project", "project", "NOUN", "appos", 4),
            ("that", "that", "PRON", "nsubj", 9),
            ("helped", "help", "VERB", "acl:relcl", 7),
            ("clinics", "clinic", "NOUN", "obj", 9),
        )
    )
    text, tokens = _sentence((*prefix, *suffix))

    def span(start: int, end: int) -> SourceRange:
        return SourceRange(
            start=tokens[start].start,
            end=tokens[end].end,
            text=text[tokens[start].start : tokens[end].end],
        )

    assert (
        native_literal_extent_owned(span(2, 3), span(2, len(tokens) - 1), span(1, 1), tokens)
        is not unrelated
    )
    wrong = span(3, len(tokens) - 1)
    assert not native_literal_extent_owned(span(2, 3), wrong, span(1, 1), tokens)
    assert complete_owned_native_literal(text, span(2, 3), span(1, 1), tokens) == (
        span(2, 3) if unrelated else span(2, len(tokens) - 1)
    )
    full_literal = span(2, len(tokens) - 1)
    inventory = build_constituent_candidate_inventory(
        source_text=text,
        event_id="sge_native_review",
        tokens=tokens,
        event_expression_start=span(1, 1).start,
        event_expression_end=span(1, 1).end,
    )
    # The initial parser excludes a relative/appositive clause from a constituent.
    assert not any(c.constituent_range == full_literal for c in inventory.constituents)
    carried = with_verified_native_literal_roles(
        inventory, text, tokens, span(1, 1), span(0, 0), full_literal
    )
    if unrelated:
        assert carried is None
    else:
        assert carried is not None and carried.exact_arguments is not None
        assert carried.exact_arguments.object == full_literal
        assert sum(c.constituent_range == full_literal for c in carried.constituents) == 1


def test_exact_reported_literal_carries_only_outer_attached_native_time() -> None:
    source, tokens = _sentence(
        (
            ("That", "that", "DET", "det", 2),
            ("month", "month", "NOUN", "obl:unmarked", 5),
            (",", ",", "PUNCT", "punct", 2),
            ("Mira", "Mira", "PROPN", "nsubj", 5),
            ("reported", "report", "VERB", "root", None),
            ("that", "that", "SCONJ", "mark", 8),
            ("Cedar", "Cedar", "PROPN", "nsubj", 8),
            ("worked", "work", "VERB", "ccomp", 5),
            ("in", "in", "ADP", "case", 10),
            ("June", "June", "PROPN", "obl", 8),
        )
    )

    def exact(first: int, last: int) -> SourceRange:
        start, end = tokens[first].start, tokens[last].end
        return SourceRange(start=start, end=end, text=source[start:end])

    predicate, subject, content = exact(4, 4), exact(3, 3), exact(5, 9)
    inventory = build_constituent_candidate_inventory(
        source_text=source,
        event_id="sge_native_report",
        tokens=tokens,
        event_expression_start=predicate.start,
        event_expression_end=predicate.end,
    )
    carried = with_verified_native_literal_roles(
        inventory, source, tokens, predicate, subject, content, time=exact(0, 1)
    )
    assert carried is not None and carried.exact_arguments is not None
    assert carried.exact_arguments.native_time == exact(0, 1)
    assert carried.exact_arguments.object == content
    assert (
        with_verified_native_literal_roles(
            inventory, source, tokens, predicate, subject, content, time=exact(8, 9)
        )
        is None
    )


@pytest.mark.parametrize(
    "case",
    (
        "plain",
        "presentation",
        "negated",
        "conditional",
        "unreviewed_context",
        "named",
        "competing",
        "quoted",
        "open_quote",
    ),
)
def test_literal_subject_review_requires_complete_exact_nominal_source(case: str) -> None:
    prefix = {
        "presentation": (
            ("[", "[", "PUNCT", "punct", 2),
            ("7", "7", "NUM", "discourse", 6),
            ("]", "]", "PUNCT", "punct", 2),
        ),
        "conditional": (("If", "if", "SCONJ", "mark", 4),),
        "unreviewed_context": (("Perhaps", "perhaps", "ADV", "discourse", 4),),
        "quoted": (('"', '"', "PUNCT", "punct", 4),),
        "open_quote": (('"', '"', "PUNCT", "punct", 4),),
    }.get(case, ())
    n = len(prefix)
    subject_word = "Mira" if case == "named" else "outage"
    predicate_index = n + 3 + int(case == "negated")
    spec = (
        *prefix,
        ("The", "the", "DET", "det", n + 2),
        (
            subject_word,
            subject_word.casefold(),
            "PROPN" if case == "named" else "NOUN",
            "nsubj",
            predicate_index,
        ),
        *((("not", "not", "PART", "advmod", predicate_index),) if case == "negated" else ()),
        ("caused", "cause", "VERB", "root", None),
        ("delays", "delay", "NOUN", "obj", predicate_index),
        (".", ".", "PUNCT", "punct", predicate_index),
        *((('"', '"', "PUNCT", "punct", predicate_index),) if case == "quoted" else ()),
    )
    source, tokens = _sentence(spec)
    roles = (
        ("ARG1", n, n + 2),
        ("PRED", predicate_index - 1, predicate_index),
        ("ARG2", predicate_index, predicate_index + 1),
    )
    if case == "competing":
        roles = (*roles, ("ARG0", n + 1, n + 2))
    receipt = _native_receipt(source, tokens, roles)

    def bind(review: bool):
        return bind_complete_predicate_arguments(
            receipt=receipt,
            source_text=source,
            tokens=tokens,
            trigger_span=(tokens[predicate_index - 1].start, tokens[predicate_index - 1].end),
            named_subjects=(),
            review_literal_subject=review,
        )

    assert bind(False) is None
    bound = bind(True)
    if case not in {"plain", "presentation"}:
        assert bound is None
        return
    assert bound is not None and bound.subject_name is None
    assert bound.subject.text == "The outage"
    assert bound.predicate.text == "caused" and bound.object.text == "delays"
    assert (bound.unasserted_prefix is not None) == (case == "presentation")
    assert bound.complete_native_literal_subject is (case != "presentation")
    if bound.unasserted_prefix is not None:
        assert bound.unasserted_prefix.text == source[: bound.statement.start]


@pytest.mark.parametrize(
    "words,first,last,expected",
    (
        (("She", "said", '"', "hello", '"', "The", "outage", "caused", "delays"), 5, 8, True),
        (("The", "outage", "caused", "delays", '"', "hello", '"'), 0, 3, True),
        (('"', "The", "outage", "caused", "delays", '"'), 1, 4, False),
        (('"', "The", "outage", "caused", "delays"), 1, 4, False),
        (("Mira", "'s", "outage", "caused", "delays"), 0, 4, True),
        (("The", "outage", "caused", "delays", '"'), 0, 3, False),
    ),
)
def test_literal_source_statement_is_outside_complete_surrounding_quote_pairs(
    words: tuple[str, ...], first: int, last: int, expected: bool
) -> None:
    from kotekomi_application.quoted_reporting import source_range_outside_quotation_scope

    source, tokens = _sentence(
        tuple(
            (word, word.casefold(), "PUNCT" if word == '"' else "NOUN", "root", None)
            for word in words
        )
    )
    start, end = tokens[first].start, tokens[last].end
    assert (
        source_range_outside_quotation_scope(
            SourceRange(start=start, end=end, text=source[start:end]), tokens
        )
        is expected
    )


@pytest.mark.parametrize(
    "case", ("complete", "wrong_carrier", "unbound", "wrong_role", "purpose_role")
)
def test_literal_reporting_review_requires_exact_native_carrier(case: str) -> None:
    prefix = (
        ("According", "accord", "VERB", "case", 3),
        ("to", "to", "ADP", "fixed", 1),
        ("Gazette", "Gazette", "PROPN", "obl", 5),
    )
    # A source-local plural nominal is not a synthetic singular actor.
    source, tokens = _sentence(
        (
            *prefix,
            ("officials", "official", "NOUN", "nsubj", 5),
            ("criticized", "criticize", "VERB", "root", None),
            ("the", "the", "DET", "det", 7),
            ("policy", "policy", "NOUN", "obj", 5),
            (".", ".", "PUNCT", "punct", 5),
        )
    )
    tokens = tuple(
        token.model_copy(update={"ud_features": "Number=Plur"}) if i == 3 else token
        for i, token in enumerate(tokens)
    )

    def span(start: int, end: int) -> SourceRange:
        left, right = tokens[start].start, tokens[end - 1].end
        return SourceRange(start=left, end=right, text=source[left:right])

    roles = (("ARGM-ADV", 0, 3), ("ARG0", 3, 4), ("PRED", 4, 5), ("ARG1", 5, 7))
    if case in {"wrong_role", "purpose_role"}:
        # Do not convert another native scope label into the reporting carrier.
        roles = (("ARGM-NEG" if case == "wrong_role" else "ARGM-PRP", 0, 3), *roles[1:])
    receipt = _native_receipt(source, tokens, roles)
    bound = bind_complete_predicate_arguments(
        receipt=receipt,
        source_text=source,
        tokens=tokens,
        trigger_span=(tokens[4].start, tokens[4].end),
        named_subjects=(span(3, 4),),
        review_literal_subject=True,
        review_reporting_carrier=(
            None if case == "unbound" else span(1, 3) if case == "wrong_carrier" else span(0, 3)
        ),
    )
    if case != "complete":
        assert bound is None
        return
    assert bound is not None and bound.subject_name is None
    assert bound.reporting_carrier == span(0, 3)
    assert bound.subject == span(3, 4)
    assert bound.object == span(5, 7)
    assert bound.statement == span(0, 7)


@pytest.mark.parametrize(
    "case",
    (
        "complete",
        "split",
        "clipped",
        "foreign_attachment",
        "overlap",
        "unknown_role",
        "conditional",
        "competing_frame",
    ),
)
def test_exact_native_purpose_retains_intent_without_outcome(case: str) -> None:
    source, tokens = _sentence(
        (
            ("Mira", "Mira", "PROPN", "nsubj", 2),
            ("opened", "open", "VERB", "root", None),
            ("depot", "depot", "NOUN", "obj", 2),
            ("for", "for", "ADP", "case", 5),
            ("relief", "relief", "NOUN", "obl", 3 if case == "foreign_attachment" else 2),
            *(
                (("if", "if", "SCONJ", "mark", 7), ("needed", "need", "VERB", "advcl", 2))
                if case == "conditional"
                else ()
            ),
            (".", ".", "PUNCT", "punct", 2),
        )
    )
    roles = (
        ("ARG0", 0, 1),
        ("PRED", 1, 2),
        ("ARG1", 2, 3),
        (
            "ARGM-ADV" if case == "unknown_role" else "ARGM-PRP",
            2 if case == "overlap" else 3,
            4 if case == "clipped" else 5,
        ),
    )
    if case == "split":
        roles = (*roles[:-1], ("ARGM-PRP", 3, 4), ("ARGM-PRP", 4, 5))
    receipt = _native_receipt(
        source, tokens, roles, *((roles,) if case == "competing_frame" else ())
    )

    def bind(carry: bool) -> DirectSourceEvent | None:
        return bind_complete_predicate_arguments(
            receipt=receipt,
            source_text=source,
            tokens=tokens,
            trigger_span=(tokens[1].start, tokens[1].end),
            named_subjects=(SourceRange(start=0, end=4, text="Mira"),),
            carry_source_purpose=carry,
        )

    assert bind(False) is None
    bound = bind(True)
    if case not in ("complete", "split"):
        assert bound is None
        return
    assert bound is not None and bound.purpose is not None
    assert bound.purpose.text == "for relief"
    assert bound.object.text == "depot" and bound.manner is None
    assert bound.statement.text == "Mira opened depot for relief"
    assert DirectSourceEvent.model_validate_json(bound.model_dump_json()) == bound
