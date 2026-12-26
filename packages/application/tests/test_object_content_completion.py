"""Bounded object-complement completion on stored source and tokens.

The fixture carries the authoritative paragraph text and the pinned dependency
 tokens from the saved Anthropic-DoD ingestion run. No model call is involved.
"""

# pyright: reportUnknownParameterType=false, reportMissingParameterType=false
# pyright: reportUnknownArgumentType=false, reportUnknownVariableType=false
# pyright: reportUnknownMemberType=false, reportArgumentType=false

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

import pytest
from kotekomi_application import (
    AssertionConstructionInputs,
    DecontextualizationEntityRef,
    EventEntityLinguisticToken,
    EventEntityReferences,
    ReferenceResolution,
    build_constituent_candidate_inventory,
    compose_event_from_resolution,
)
from kotekomi_application.decontextualization_composition import (
    ObjectContentCompletion,
    derive_object_content_completion,
    derive_object_title_option,
)
from kotekomi_application.source_ranges import SourceRange
from kotekomi_domain import AssertionType, AttributionBasis, SourceAuthority

EXPECTED_PHRASE = (
    'a blog post rebuffing "inaccurate claims" '
    "from the Trump administration on Anthropic's policies"
)


FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "pipelines"
    / "tests"
    / "fixtures"
    / "ira"
    / "blog_post_case.json"
)


def _case() -> dict[str, object]:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def _tokens(case: dict[str, object]) -> tuple[EventEntityLinguisticToken, ...]:
    return tuple(
        EventEntityLinguisticToken.model_validate(item)
        for item in case["tokens"]  # type: ignore[index]
    )


def _selection(case: dict[str, object]):
    from kotekomi_application.source_grounded_selection import (
        select_source_grounded_constituents,
    )

    tokens = _tokens(case)
    source_text = str(case["source_text"])
    event_id = str(case["event_id"])
    inventory = build_constituent_candidate_inventory(
        source_text=source_text,
        event_id=event_id,
        tokens=tokens,
        event_expression_start=int(case["trigger_start"]),  # type: ignore[arg-type]
        event_expression_end=int(case["trigger_end"]),  # type: ignore[arg-type]
    )
    return inventory, select_source_grounded_constituents(
        event_id=event_id,
        source_text=source_text,
        inventory=inventory,
        trigger_head_start=int(case["trigger_start"]),  # type: ignore[arg-type]
        trigger_head_end=int(case["trigger_end"]),  # type: ignore[arg-type]
        tokens=tokens,
    )


SIMPLE_TEXT = "Amodei published a post praising fraud"


def _simple_tokens():
    """One coherent sentence: Amodei published a post praising fraud."""
    from kotekomi_application import EventEntityLinguisticToken

    def token(token_id, text, start, end, pos, relation, head):
        return EventEntityLinguisticToken(
            token_id=token_id,
            sentence_id="s1",
            text=text,
            start=start,
            end=end,
            lemma=text.casefold(),
            part_of_speech=pos,
            dependency_relation=relation,
            head_token_id=head,
        )

    return (
        token("t1", "Amodei", 0, 6, "PROPN", "nsubj", "t2"),
        token("t2", "published", 7, 16, "VERB", "root", None),
        token("t3", "a", 17, 18, "DET", "det", "t4"),
        token("t4", "post", 19, 23, "NOUN", "obj", "t2"),
        token("t5", "praising", 24, 32, "VERB", "acl", "t4"),
        token("t6", "fraud", 33, 38, "NOUN", "obj", "t5"),
    )


def test_participial_complement_completes_the_object() -> None:
    """A simple complement completes the phrase source-exactly."""
    from kotekomi_application import SourceRange
    from kotekomi_application.decontextualization_composition import (
        derive_object_content_completion,
    )

    completion = derive_object_content_completion(
        event_id="sge_simple_complement",
        source_text=SIMPLE_TEXT,
        tokens=_simple_tokens(),
        selected_object_range=SourceRange(start=17, end=23, text="a post"),
    )

    assert completion is not None
    assert completion.completed_range.text == "a post praising fraud"


def test_participial_complement_holds_a_clause_before_its_governing_noun() -> None:
    from kotekomi_application import SourceRange
    from kotekomi_application.decontextualization_composition import ObjectComplementUnsupported

    *prefix, object_noun = _simple_tokens()
    text = SIMPLE_TEXT[: object_noun.start] + "documented fraud"
    nested_clause = EventEntityLinguisticToken(
        token_id="t6",
        sentence_id="s1",
        text="documented",
        start=33,
        end=43,
        lemma="document",
        part_of_speech="VERB",
        dependency_relation="acl",
        head_token_id="t7",
    )
    fraud = object_noun.model_copy(update={"token_id": "t7", "start": 44, "end": 49})

    with pytest.raises(ObjectComplementUnsupported, match="governs a further clause"):
        derive_object_content_completion(
            event_id="sge_nested_complement",
            source_text=text,
            tokens=(*prefix, nested_clause, fraud),
            selected_object_range=SourceRange(start=17, end=23, text="a post"),
        )


def test_blog_post_complement_is_unsupported_because_it_governs_a_clause() -> None:
    """The stored blog-post complement governs an advcl, so it is held, not truncated."""
    from kotekomi_application.decontextualization_composition import (
        ObjectComplementUnsupported,
    )

    case = _case()
    _, selection = _selection(case)
    object_role = next(role for role in selection.realized_roles if role.role.value == "object")

    with pytest.raises(ObjectComplementUnsupported):
        derive_object_content_completion(
            event_id=str(case["event_id"]),
            source_text=str(case["source_text"]),
            tokens=_tokens(case),
            selected_object_range=object_role.conjuncts[0].canonical_boundary,
        )


def test_coordinated_complement_is_unsupported() -> None:
    """A complement that governs coordination is an explicit unsupported outcome."""
    from kotekomi_application import EventEntityLinguisticToken, SourceRange
    from kotekomi_application.decontextualization_composition import (
        ObjectComplementUnsupported,
    )

    text = "a post praising fraud and hiding losses published"
    tokens = (
        EventEntityLinguisticToken(
            token_id="t1",
            sentence_id="s1",
            text="a",
            start=0,
            end=1,
            lemma="a",
            part_of_speech="DET",
            dependency_relation="det",
            head_token_id="t2",
        ),
        EventEntityLinguisticToken(
            token_id="t2",
            sentence_id="s1",
            text="post",
            start=2,
            end=6,
            lemma="post",
            part_of_speech="NOUN",
            dependency_relation="obj",
            head_token_id="t9",
        ),
        EventEntityLinguisticToken(
            token_id="t3",
            sentence_id="s1",
            text="praising",
            start=7,
            end=15,
            lemma="praise",
            part_of_speech="VERB",
            dependency_relation="acl",
            head_token_id="t2",
        ),
        EventEntityLinguisticToken(
            token_id="t4",
            sentence_id="s1",
            text="fraud",
            start=16,
            end=21,
            lemma="fraud",
            part_of_speech="NOUN",
            dependency_relation="obj",
            head_token_id="t3",
        ),
        EventEntityLinguisticToken(
            token_id="t5",
            sentence_id="s1",
            text="and",
            start=22,
            end=25,
            lemma="and",
            part_of_speech="CCONJ",
            dependency_relation="cc",
            head_token_id="t6",
        ),
        EventEntityLinguisticToken(
            token_id="t6",
            sentence_id="s1",
            text="hiding",
            start=26,
            end=32,
            lemma="hide",
            part_of_speech="VERB",
            dependency_relation="conj",
            head_token_id="t3",
        ),
        EventEntityLinguisticToken(
            token_id="t7",
            sentence_id="s1",
            text="losses",
            start=33,
            end=39,
            lemma="loss",
            part_of_speech="NOUN",
            dependency_relation="obj",
            head_token_id="t6",
        ),
        EventEntityLinguisticToken(
            token_id="t9",
            sentence_id="s1",
            text="published",
            start=40,
            end=49,
            lemma="publish",
            part_of_speech="VERB",
            dependency_relation="root",
            head_token_id=None,
        ),
    )

    with pytest.raises(ObjectComplementUnsupported):
        derive_object_content_completion(
            event_id="sge_complement_case",
            source_text=text,
            tokens=tokens,
            selected_object_range=SourceRange(start=0, end=6, text="a post"),
        )


def _compose_from(*, text, tokens, trigger, subject, completion, event_id, digest):
    """Compose one Event from an explicit source, token graph, and completion."""
    from kotekomi_application import (
        SourceRange,
        build_constituent_candidate_inventory,
    )

    inventory = build_constituent_candidate_inventory(
        source_text=text,
        event_id=event_id,
        tokens=tokens,
        event_expression_start=trigger[0],
        event_expression_end=trigger[1],
    )
    entity = "org_complement_probe"
    resolution = ReferenceResolution(
        references=EventEntityReferences(
            entities=(
                DecontextualizationEntityRef(
                    entity_id=entity,
                    entity_kind="organization",
                    canonical_name="probe",
                    accepted_source_occurrences=(
                        SourceRange(
                            start=subject[0],
                            end=subject[1],
                            text=text[subject[0] : subject[1]],
                        ),
                    ),
                ),
            ),
            subject_value_authorizations=(),
        ),
        diagnostics=(),
    )
    inputs = AssertionConstructionInputs(
        predicate_by_label={"published": "published"},
        identity_by_entity={entity: entity},
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        source_id="src_complement_probe",
        evidence_target_id="etg_complement_probe",
        constructed_at=datetime(2026, 1, 1, tzinfo=UTC),
    )
    return compose_event_from_resolution(
        event_id=event_id,
        source_text=text,
        source_text_sha256=digest,
        inventory=inventory,
        trigger_head_start=trigger[0],
        trigger_head_end=trigger[1],
        tokens=tokens,
        resolution=resolution,
        assertion_inputs=inputs,
        object_completion=completion,
    )


def _simple_compose(completion):
    import hashlib

    return _compose_from(
        text=SIMPLE_TEXT,
        tokens=_simple_tokens(),
        trigger=(7, 16),
        subject=(0, 6),
        completion=completion,
        event_id="sge_simple_complement",
        digest=hashlib.sha256(SIMPLE_TEXT.encode()).hexdigest(),
    )


def test_missing_completion_holds_instead_of_truncating() -> None:
    """A required completion that the caller omits produces an explicit hold."""
    record = _simple_compose(None)

    assert record.status.value == "held"
    assert record.hold_reason == "object_complement_required"
    assert record.assertion is None


def test_supplied_completion_reaches_the_assertion() -> None:
    """The validated completion becomes the Assertion object value."""
    from kotekomi_application import SourceRange
    from kotekomi_application.decontextualization_composition import (
        derive_object_content_completion,
    )

    completion = derive_object_content_completion(
        event_id="sge_simple_complement",
        source_text=SIMPLE_TEXT,
        tokens=_simple_tokens(),
        selected_object_range=SourceRange(start=17, end=23, text="a post"),
    )
    record = _simple_compose(completion)

    assert record.status.value == "composed"
    assert record.assertion is not None
    assert record.assertion.object_value == "a post praising fraud"


def test_invented_completion_text_is_rejected() -> None:
    """A shape-valid but source-false completion cannot reach the Assertion."""
    from kotekomi_application import SourceRange

    invented = ObjectContentCompletion(
        event_id="sge_simple_complement",
        selected_object_range=SourceRange(start=17, end=23, text="a post"),
        completed_range=SourceRange(start=17, end=38, text="X" * 21),
    )

    with pytest.raises(ValueError, match="permitted derivation"):
        _simple_compose(invented)


def test_unsupported_complement_holds_even_without_a_supplied_completion() -> None:
    """Omitting the completion cannot bypass a required-but-unsupported complement."""
    import hashlib

    case = _case()
    record = _compose_from(
        text=str(case["source_text"]),
        tokens=_tokens(case),
        trigger=(int(case["trigger_start"]), int(case["trigger_end"])),
        subject=(int(case["subject_start"]), int(case["subject_end"])),
        completion=None,
        event_id=str(case["event_id"]),
        digest=str(case["source_text_sha256"]),
    )

    assert record.status.value == "held"
    assert record.hold_reason == "unsupported_object_complement"
    assert record.assertion is None
    assert hashlib.sha256(str(case["source_text"]).encode()).hexdigest()


def _signing_title(*, modal: bool = False):
    verb = "sign" if modal else "signed"
    predicate = f"might {verb}" if modal else verb
    source = f'Mira {predicate} a resolution "Improving Bus Access".'
    rows = (
        ("Mira", "PROPN", "nsubj", "t2"),
        (verb, "VERB", "root", None),
        ("a", "DET", "det", "t4"),
        ("resolution", "NOUN", "obj", "t2"),
        ('"', "PUNCT", "punct", "t6"),
        ("Improving", "VERB", "advcl", "t2"),
        ("Bus", "NOUN", "compound", "t8"),
        ("Access", "NOUN", "obj", "t6"),
        ('"', "PUNCT", "punct", "t6"),
        (".", "PUNCT", "punct", "t2"),
    )
    end = 0
    tokens = []
    for ordinal, (text, pos, relation, head) in enumerate(rows, 1):
        start = source.index(text, end)
        end = start + len(text)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{ordinal}",
                sentence_id="s1",
                text=text,
                start=start,
                end=end,
                lemma="sign" if ordinal == 2 else text.casefold(),
                part_of_speech=pos,
                dependency_relation=relation,
                head_token_id=head,
            )
        )
    object_range = SourceRange(start=tokens[2].start, end=tokens[3].end, text="a resolution")
    if modal:
        tokens.insert(
            1,
            EventEntityLinguisticToken(
                token_id="t11",
                sentence_id="s1",
                text="might",
                start=5,
                end=10,
                lemma="might",
                part_of_speech="AUX",
                dependency_relation="aux",
                head_token_id="t2",
            ),
        )
    return source, tuple(tokens), object_range


def test_signing_quote_is_an_explicit_option_not_ordinary_completion() -> None:
    source, tokens, obj = _signing_title()
    bounds = (tokens[1].start, tokens[1].end)
    args = dict(event_id="sge_fixture", source_text=source, tokens=tokens)
    assert (
        derive_object_content_completion(**args, selected_object_range=obj, trigger_span=bounds)
        is None
    )
    offer = derive_object_title_option(**args, selected_object_range=obj, trigger_span=bounds)
    assert offer is not None and offer.quoted_title is not None
    assert offer.selected_object_range == obj
    assert offer.quoted_title.text == '"Improving Bus Access"'
    assert offer.completed_range.text == 'a resolution "Improving Bus Access"'
    assert (
        source[offer.completed_range.start : offer.completed_range.end]
        == offer.completed_range.text
    )


def test_modal_signing_does_not_offer_an_observed_object_title() -> None:
    source, tokens, obj = _signing_title(modal=True)
    head = next(token for token in tokens if token.token_id == "t2")
    assert (
        derive_object_title_option(
            event_id="sge_fixture",
            source_text=source,
            tokens=tokens,
            selected_object_range=obj,
            trigger_span=(head.start, head.end),
        )
        is None
    )


@pytest.mark.parametrize(
    "case",
    [
        "foreign_governor",
        "unrelated_speech",
        "wrong_object",
        "two_clauses",
        "no_quote",
        "different_closing_quote",
    ],
)
def test_signing_title_offer_rejects_unbound_or_competing_ranges(case: str) -> None:
    source, tokens, obj = _signing_title()
    bounds = (tokens[1].start, tokens[1].end)
    tokens = list(tokens)
    if case == "foreign_governor":
        tokens[5] = tokens[5].model_copy(update={"head_token_id": tokens[8].token_id})
    elif case == "unrelated_speech":
        tokens[6] = tokens[6].model_copy(
            update={"dependency_relation": "nsubj", "head_token_id": "t6"}
        )
    elif case == "wrong_object":
        obj = SourceRange(start=tokens[3].start, end=tokens[3].end, text=tokens[3].text)
    elif case == "two_clauses":
        tokens[7] = tokens[7].model_copy(
            update={"dependency_relation": "advcl", "head_token_id": "t2"}
        )
    elif case == "different_closing_quote":
        end = tokens[8].start
        source = source[:end] + "'" + source[end + 1 :]
        tokens[8] = tokens[8].model_copy(update={"text": "'"})
    else:
        source = source[: obj.end] + "."
        tokens = tokens[:4]
    assert (
        derive_object_title_option(
            event_id="sge_fixture",
            source_text=source,
            tokens=tuple(tokens),
            selected_object_range=obj,
            trigger_span=bounds,
        )
        is None
    )
