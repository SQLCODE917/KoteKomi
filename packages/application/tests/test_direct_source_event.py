"""A bounded realized main clause needs complete exact Source roles, not a frame."""

from __future__ import annotations

from dataclasses import asdict
from pathlib import Path
from typing import cast

import pytest
from kotekomi_application import LinguisticAnalysis
from kotekomi_application.clause_content import derive_clause_content
from kotekomi_application.decontextualization_composition import DecontextualizationRoleKind
from kotekomi_application.direct_source_event import derive_direct_source_event
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.exact_argument_interpretation import (
    ExactArgumentRule,
    interpret_exact_arguments,
    validate_exact_argument_interpretation,
)
from kotekomi_application.parser_constituent_candidate_generation import (
    build_constituent_candidate_inventory,
)
from kotekomi_application.semantic_proposition import (
    DirectSourceEvent,
    render_bound_event_proposition,
)
from kotekomi_application.source_grounded_selection import (
    SourceGroundedSelectionStatus,
    role_boundary_ranges,
    select_source_grounded_constituents,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.standing_fact_actor_role import actor_role_title
from kotekomi_application.subject_names import source_named_subject
from kotekomi_application.trigger_dependencies import children_by_head
from pydantic import BaseModel, JsonValue, TypeAdapter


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
    assert candidate.subject_name.text == "Mira"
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


@pytest.mark.parametrize(
    "variant",
    ("supported", "negated_root", "modal_root", "wrong_counterpart_attachment", "unclosed_quote"),
)
def test_governed_threat_preserves_content_and_preceding_time_without_promoting_action(
    variant: str,
) -> None:
    specification = (
        ("After", "after", "SCONJ", "mark", 3),
        ("Mira", "Mira", "PROPN", "nsubj", 3),
        ("declined", "decline", "VERB", "advcl", 7),
        (",", ",", "PUNCT", "punct", 3),
        ("the", "the", "DET", "det", 6),
        ("committee", "committee", "NOUN", "nsubj", 7),
        ("threatened", "threaten", "VERB", "root", None),
        ("to", "to", "PART", "mark", 9),
        ("withdraw", "withdraw", "VERB", "xcomp", 7),
        ("its", "its", "PRON", "nmod:poss", 11),
        ("funds", "fund", "NOUN", "obj", 9),
        ("from", "from", "ADP", "case", 14),
        ("the", "the", "DET", "det", 14),
        ("foundation", "foundation", "NOUN", "nmod", 11),
        (".", ".", "PUNCT", "punct", 7),
    )
    if variant in {"negated_root", "modal_root", "unclosed_quote"}:
        added = {
            "negated_root": ("not", "not", "ADV", "advmod", 7),
            "modal_root": ("could", "could", "AUX", "aux", 7),
            "unclosed_quote": ('"', '"', "PUNCT", "punct", 7),
        }[variant]
        specification = (*specification, added)
    elif variant == "wrong_counterpart_attachment":
        specification = (
            *specification[:13],
            ("foundation", "foundation", "NOUN", "obl", 9),
            specification[14],
        )
    if variant != "supported":
        assert _derive(specification, "threatened") is None
        return
    candidate = _derive(specification, "threatened")
    assert candidate is not None
    assert candidate.subject.text == "the committee"
    assert candidate.predicate_label == "threaten"
    assert candidate.object.text == "to withdraw its funds from the foundation"
    assert candidate.time is not None and candidate.time.text == "After Mira declined"
    assert candidate.governed_action is not None and candidate.governed_action.text == "withdraw"
    assert tuple(r.text for r in candidate.required_references) == (
        "the committee",
        "its",
        "the foundation",
    )
    assert _derive(specification, "withdraw") is None


class CapturedDirectSourceCase(BaseModel):
    case: str
    source: str
    admitted: bool
    analysis: LinguisticAnalysis


_PUBLIC_CASES = TypeAdapter(tuple[CapturedDirectSourceCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/public-perfect-action.json").read_bytes()
)


@pytest.mark.parametrize("case", _PUBLIC_CASES, ids=[case.case for case in _PUBLIC_CASES])
def test_public_present_perfect_uses_one_exact_source_role_owner(
    case: CapturedDirectSourceCase,
) -> None:
    source = case.source
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.text == "criticized")
    event_id = "sge_public_perfect_fixture"
    exact = interpret_exact_arguments(source_text=source, predicate_head=head, tokens=tokens)
    bound = derive_direct_source_event(
        event_id=event_id, source_text=source, tokens=tokens, trigger_span=(head.start, head.end)
    )
    if not case.admitted:
        assert exact is None or exact.rule is not ExactArgumentRule.PUBLIC_PERFECT_TRANSITIVE
        assert bound is None
        return
    assert exact is not None and exact.rule is ExactArgumentRule.PUBLIC_PERFECT_TRANSITIVE
    assert bound is not None and bound.public_perfect_predicate == exact.public_perfect_predicate
    assert (
        bound.public_perfect_predicate is not None
        and bound.public_perfect_predicate.auxiliary.text == "has"
    )
    assert bound.public_perfect_predicate.manner.text == (
        "openly" if case.case == "titled_open" else "publicly"
    )
    assert bound.subject_name.text == "Harper Diaz"
    assert bound.object.text == "Jordan Lee's proposal for a new library"
    assert bound.statement.text == source.removesuffix(".")
    validate_exact_argument_interpretation(interpretation=exact, source_text=source, tokens=tokens)
    inventory = build_constituent_candidate_inventory(
        source_text=source,
        event_id=event_id,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    assert inventory.exact_arguments == exact
    selected = select_source_grounded_constituents(
        event_id=event_id,
        source_text=source,
        inventory=inventory,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
        tokens=tokens,
    )
    assert selected.status is SourceGroundedSelectionStatus.SELECTED
    assert role_boundary_ranges(selected, source) == {
        DecontextualizationRoleKind.SUBJECT: bound.subject,
        DecontextualizationRoleKind.OBJECT: bound.object,
    }


_GOVERNING_CLASSIFICATION_CASES = TypeAdapter(tuple[CapturedDirectSourceCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/governing-classification.json").read_bytes()
)


@pytest.mark.parametrize(
    "case",
    _GOVERNING_CLASSIFICATION_CASES,
    ids=[case.case for case in _GOVERNING_CLASSIFICATION_CASES],
)
def test_governing_classification_does_not_assert_the_prospective_label_or_consequence(
    case: CapturedDirectSourceCase,
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    governor = next(t for t in tokens if t.lemma == "move")
    bound = derive_direct_source_event(
        event_id="sge_governing_move_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(governor.start, governor.end),
    )
    if not case.admitted:
        assert bound is None
        return
    assert bound is not None
    assert bound.predicate_label == "move"
    assert bound.governed_action is not None and bound.governed_action.text == "label"
    assert bound.governing_classification is not None
    expected = case.source.split(", which", 1)[0].removesuffix(".")
    assert bound.statement.text == expected
    assert bound.object.text == expected.split("moved ", 1)[1]
    assert bound.governing_classification.classification.text == 'a "' + expected.split('a "', 1)[1]
    modifier = next((x for x in ("additionally", "also") if x in expected), None)
    assert (
        bound.governing_classification.additive.text
        if bound.governing_classification.additive
        else None
    ) == modifier
    consequence = bound.governing_classification.conditional_consequence
    assert (consequence.text if consequence else None) == (
        ", which" + case.source.split(", which", 1)[1].removesuffix(".")
        if ", which" in case.source
        else None
    )
    assert not bound.required_references
    action = next(t for t in tokens if t.lemma == "label" and t.part_of_speech == "VERB")
    assert (
        derive_direct_source_event(
            event_id="sge_governing_move_fixture_child",
            source_text=case.source,
            tokens=tokens,
            trigger_span=(action.start, action.end),
        )
        is None
    )


_ROOT_REPORTED_CASES = TypeAdapter(tuple[CapturedDirectSourceCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/root-reported-clause.json").read_bytes()
)


@pytest.mark.parametrize(
    "case", _ROOT_REPORTED_CASES, ids=[case.case for case in _ROOT_REPORTED_CASES]
)
def test_realized_root_report_keeps_projected_content_and_unasserted_quoted_tail(
    case: CapturedDirectSourceCase,
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.lemma == "announce")
    bound = derive_direct_source_event(
        event_id="sge_root_report_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )
    if not case.admitted:
        assert bound is None
        return
    assert bound is not None and bound.predicate_label == "announce"
    statement, tail = case.source.split(", criticizing", 1)
    assert bound.statement.text == statement
    assert bound.object.text == statement.split("announced ", 1)[1]
    assert bound.reported_unasserted_context is not None
    assert bound.reported_unasserted_context.text == ", criticizing" + tail.removesuffix(".")
    shared = derive_clause_content(
        source_text=case.source, tokens=tokens, trigger_span=(head.start, head.end)
    )
    assert shared is not None and shared.projected_report is not None
    assert shared.phrase.text == case.source.split("announced ", 1)[1].removesuffix(".")
    assert shared.projected_report.phrase == bound.object
    assert shared.projected_report.unasserted_context == bound.reported_unasserted_context
    assert bound.time is not None and bound.time.text == statement.split(",", 1)[0]
    assert bound.governed_action is None and not bound.required_references
    child = next(
        t for t in tokens if t.head_token_id == head.token_id and t.dependency_relation == "ccomp"
    )
    assert (
        derive_direct_source_event(
            event_id="sge_root_report_child",
            source_text=case.source,
            tokens=tokens,
            trigger_span=(child.start, child.end),
        )
        is None
    )


_REPORT_TITLE_CASES = TypeAdapter(tuple[CapturedDirectSourceCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/report-title-nominal.json").read_bytes()
)


@pytest.mark.parametrize(
    "case", _REPORT_TITLE_CASES, ids=[case.case for case in _REPORT_TITLE_CASES]
)
def test_named_report_with_title_and_nominal_additive_content_keeps_full_prospective_claim(
    case: CapturedDirectSourceCase,
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.lemma == "state")
    bound = derive_direct_source_event(
        event_id="sge_title_report_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )
    if not case.admitted:
        assert bound is None
        return
    assert bound is not None and bound.predicate_label == "state"
    name = "Harper Diaz" if case.case == "postnominal_report" else "Ramos"
    start = case.source.index(name)
    assert bound.subject_name == SourceRange(start=start, end=start + len(name), text=name)
    assert bound.subject.text == case.source[start : head.start].rstrip()
    assert bound.statement.text == case.source.removesuffix(".")
    assert bound.object.text == case.source.split("stated ", 1)[1].removesuffix(".")
    assert bound.time is not None and bound.time.text == case.source.split(",", 1)[0]
    assert bound.governed_action is None and bound.reported_unasserted_context is None
    assert "would expand" in bound.object.text and " and " in bound.object.text
    # Title geometry can support naming this reported actor, not independently assert the title.
    assert actor_role_title(case.source, tokens, bound.subject_name) is None
    child = next(
        t for t in tokens if t.head_token_id == head.token_id and t.dependency_relation == "ccomp"
    )
    assert (
        derive_direct_source_event(
            event_id="sge_title_report_child",
            source_text=case.source,
            tokens=tokens,
            trigger_span=(child.start, child.end),
        )
        is None
    )


@pytest.mark.parametrize(
    "case",
    [
        case
        for case in _REPORT_TITLE_CASES
        if case.case in {"postnominal_report", "participial_nominal", "title_not_actor"}
    ],
    ids=lambda case: case.case,
)
def test_report_actor_uses_exact_title_geometry_without_standalone_role_publication(
    case: CapturedDirectSourceCase,
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.lemma == "state")
    subject_head = next(
        t for t in tokens if t.head_token_id == head.token_id and t.dependency_relation == "nsubj"
    )
    result = source_named_subject(case.source, subject_head, tokens, children_by_head(tokens))
    if case.case == "title_not_actor":
        assert result is None
        return
    assert result is not None
    subject, name = result
    assert name.text == ("Harper Diaz" if case.case == "postnominal_report" else "Ramos")
    assert subject.text == case.source[name.start : head.start].rstrip()
    assert actor_role_title(case.source, tokens, name) is None


_CAUSAL_CASES = TypeAdapter(tuple[CapturedDirectSourceCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/causal-effect.json").read_bytes()
)


@pytest.mark.parametrize("case", _CAUSAL_CASES, ids=[case.case for case in _CAUSAL_CASES])
def test_realized_causal_effect_uses_exact_object_controller_without_inventing_cause(
    case: CapturedDirectSourceCase,
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.lemma in {"abandon", "withdraw"})
    bound = derive_direct_source_event(
        event_id="sge_causal_effect_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )
    if not case.admitted:
        assert bound is None
        return
    assert bound is not None
    name = {
        "named_appositive": "Harbor Fund",
        "numeric_controller": "2040 Capital",
        "direct_appositive": "Northbridge Capital",
    }.get(case.case, "Cedar Foundation")
    cause = case.source.split(" caused ", 1)[0]
    effect_object = case.source.split(f"to {head.text} ", 1)[1].removesuffix(".")
    assert bound.subject_name.text == bound.subject.text == name
    assert bound.predicate.text == head.text and bound.object.text == effect_object
    assert bound.statement.text == case.source.removesuffix(".")
    assert bound.time is None and bound.governed_action is None
    assert bound.causal_effect is not None
    scope = bound.causal_effect
    assert scope.cause.text == cause
    assert scope.governor.text == "caused" and scope.marker.text == "to"
    context = case.source[bound.subject.end : scope.marker.start].strip()
    assert (scope.appositive_context.text if scope.appositive_context else "") == context
    assert render_bound_event_proposition(bound) == (
        f"{cause} caused {name} to {head.text} {effect_object}"
    )
    governor = next(t for t in tokens if t.lemma == "cause")
    # The source owns only one exact cause+effect assertion, not a second bare cause Event.
    assert (
        derive_direct_source_event(
            event_id="sge_causal_governor",
            source_text=case.source,
            tokens=tokens,
            trigger_span=(governor.start, governor.end),
        )
        is None
    )


class SentenceWindowTarget(BaseModel):
    trigger: str
    start: int
    end: int
    admitted: bool
    sentence_start: int
    sentence_end: int
    local_bound: DirectSourceEvent | None


class SentenceWindowCase(BaseModel):
    case: str
    source: str
    analysis: LinguisticAnalysis
    targets: tuple[SentenceWindowTarget, ...]


_SENTENCE_CASES = TypeAdapter(tuple[SentenceWindowCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/sentence-local-events.json").read_bytes()
)


def _expected_absolute_ranges(value: JsonValue, origin: int) -> JsonValue:
    # A test oracle only: project exact ranges from already-supported single-sentence
    # packets. No new role or scope judgement is involved.
    if isinstance(value, dict):
        if set(value) == {"start", "end", "text"}:
            start, end = value["start"], value["end"]
            assert isinstance(start, int) and isinstance(end, int)
            return {**value, "start": start + origin, "end": end + origin}
        return {k: _expected_absolute_ranges(v, origin) for k, v in value.items()}
    if isinstance(value, list):
        return [_expected_absolute_ranges(v, origin) for v in value]
    return value


@pytest.mark.parametrize(
    ("case", "target"),
    [
        pytest.param(case, target, id=f"{case.case}-{target.trigger}")
        for case in _SENTENCE_CASES
        for target in case.targets
    ],
)
def test_sentence_local_owner_preserves_every_exact_bound_range_and_sibling_context(
    case: SentenceWindowCase, target: SentenceWindowTarget
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    bound = derive_direct_source_event(
        event_id="sge_sentence_window_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(target.start, target.end),
    )
    if not target.admitted:
        assert bound is None
        return
    assert bound is not None
    assert target.local_bound is not None
    actual = bound.model_dump(mode="json")
    assert actual.pop("source_sentence") == {
        "start": target.sentence_start,
        "end": target.sentence_end,
        "text": case.source[target.sentence_start : target.sentence_end],
    }
    assert actual == _expected_absolute_ranges(
        cast(JsonValue, target.local_bound.model_dump(mode="json")), target.sentence_start
    )
    assert render_bound_event_proposition(bound) == render_bound_event_proposition(
        target.local_bound
    )


def test_sentence_window_rejects_a_cross_sentence_dependency_and_forged_source_witness() -> None:
    case = next(case for case in _SENTENCE_CASES if case.case == "plain_two")
    second = case.targets[1]
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.start == second.start)
    foreign = tuple(
        t.model_copy(update={"head_token_id": tokens[0].token_id}) if t == head else t
        for t in tokens
    )
    with pytest.raises(ValueError, match="Source or dependencies"):
        derive_direct_source_event(
            event_id="sge_foreign_sentence_head",
            source_text=case.source,
            tokens=foreign,
            trigger_span=(second.start, second.end),
        )
    bound = derive_direct_source_event(
        event_id="sge_sentence_witness",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(second.start, second.end),
    )
    assert bound is not None
    forged = bound.model_dump(mode="json")
    forged["source_sentence"] = {
        "start": bound.predicate.start,
        "end": bound.statement.end,
        "text": case.source[bound.predicate.start : bound.statement.end],
    }
    with pytest.raises(ValueError, match="outside its exact Source sentence"):
        DirectSourceEvent.model_validate(forged)


def test_sentence_window_does_not_promote_a_parser_split_inside_another_proper_name() -> None:
    case = next(case for case in _SENTENCE_CASES if case.case == "plain_two")
    original = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    first = next(t for t in original if t.text == "Harper")
    second = next(t for t in original if t.text == "Diaz")
    action = next(t for t in original if t.text == "published")
    # Source-disjoint structural fault injection reproduces the observed split-name
    # parser shape without changing source characters or inventing a speaker.
    split = tuple(
        t.model_copy(update={"dependency_relation": "root", "head_token_id": None})
        if t == first
        else t.model_copy(
            update={
                "sentence_id": "s3",
                "dependency_relation": "nsubj",
                "head_token_id": action.token_id,
            }
        )
        if t == second
        else t.model_copy(update={"sentence_id": "s3"})
        if t.sentence_id == first.sentence_id
        else t
        for t in original
    )
    assert (
        derive_direct_source_event(
            event_id="sge_split_proper_name",
            source_text=case.source,
            tokens=split,
            trigger_span=(action.start, action.end),
        )
        is None
    )


_QUOTED_PROGRESSIVE_CASES = TypeAdapter(tuple[CapturedDirectSourceCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/quoted-progressive-report.json").read_bytes()
)


@pytest.mark.parametrize(
    "case", _QUOTED_PROGRESSIVE_CASES, ids=[case.case for case in _QUOTED_PROGRESSIVE_CASES]
)
def test_stated_closed_progressive_quote_is_content_of_only_the_outer_report(
    case: CapturedDirectSourceCase,
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.lemma == "state")
    bound = derive_direct_source_event(
        event_id="sge_stated_quote_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )
    if not case.admitted:
        assert bound is None
        return
    assert bound is not None
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    sentence_start, sentence_end = sentence[0].start, sentence[-1].end
    source = case.source[sentence_start:sentence_end]
    content = source.split("stated ", 1)[1]
    name = "Ramos" if case.case == "plain_named" else "Mira"
    time = "In July 2025" if case.case == "plain_named" else "In June 2024"
    assert bound.subject_name.text == name
    assert bound.predicate_label == "state" and bound.predicate.text == "stated"
    assert bound.object.text == content
    assert bound.time is not None and bound.time.text == time
    statement = f"{time}, {name} stated {content}"
    assert bound.statement.text == statement
    assert render_bound_event_proposition(bound) == statement
    assert bound.governed_action is None and not bound.required_references
    assert bound.reported_unasserted_context is None
    if case.case == "two_closed_sentences":
        assert bound.source_sentence == SourceRange(
            start=sentence_start, end=sentence_end, text=source
        )
        assert "Ramos published" not in statement
    else:
        assert bound.source_sentence is None
    # The alleged activity is content of a Source report, not an asserted inner Event.
    clause = next(
        t for t in tokens if t.head_token_id == head.token_id and t.dependency_relation == "ccomp"
    )
    assert (
        derive_direct_source_event(
            event_id="sge_quoted_progressive_child",
            source_text=case.source,
            tokens=tokens,
            trigger_span=(clause.start, clause.end),
        )
        is None
    )


_REFERENCED_REPORT_CASES = TypeAdapter(tuple[CapturedDirectSourceCase, ...]).validate_json(
    (Path(__file__).parent / "fixtures/referenced-report.json").read_bytes()
)


@pytest.mark.parametrize(
    "case", _REFERENCED_REPORT_CASES, ids=[case.case for case in _REFERENCED_REPORT_CASES]
)
def test_prospective_report_preserves_one_exact_inner_reference_without_outer_substitution(
    case: CapturedDirectSourceCase,
) -> None:
    tokens = tuple(
        EventEntityLinguisticToken.model_validate(asdict(t)) for t in case.analysis.tokens
    )
    head = next(t for t in tokens if t.lemma == "announce")
    bound = derive_direct_source_event(
        event_id="sge_referenced_report_fixture",
        source_text=case.source,
        tokens=tokens,
        trigger_span=(head.start, head.end),
    )
    if not case.admitted:
        assert bound is None
        return
    assert bound is not None
    assert bound.predicate_label == "announce" and bound.predicate.text == "announced"
    assert bound.subject_name.text in {"Rivera", "Riverton Foundation", "Mora"}
    assert bound.time is not None and bound.time.text in {
        "The following month",
        "In June 2024",
        "In July 2025",
    }
    assert bound.governed_action is None and not bound.required_references
    assert bound.reported_unasserted_context is None
    reference = bound.reported_subject_reference
    assert reference is not None and reference.text in {"she", "it"}
    assert case.source[reference.start : reference.end] == reference.text
    assert bound.object.text.startswith("that " + reference.text + " would ")
    assert bound.statement.text == case.source[bound.statement.start : bound.statement.end]
    assert "Singh" not in bound.object.text
    child = next(
        t for t in tokens if t.head_token_id == head.token_id and t.dependency_relation == "ccomp"
    )
    assert (
        derive_direct_source_event(
            event_id="sge_referenced_report_child",
            source_text=case.source,
            tokens=tokens,
            trigger_span=(child.start, child.end),
        )
        is None
    )
