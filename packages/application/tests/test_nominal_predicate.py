"""Controlled grammatical contrasts. These are development examples, not held-out cases."""

import pytest
from kotekomi_application import (
    ConstituentCandidateInventory,
    DecontextualizationHoldReason,
    DecontextualizationStatus,
    EventEntityLinguisticToken,
    SourceGroundedSelectionResult,
    SourceGroundedSelectionStatus,
    build_constituent_candidate_inventory,
    build_decontextualized_proposition,
    select_source_grounded_constituents,
)
from kotekomi_application.decontextualization_composition import DecontextualizationEntityRef
from kotekomi_application.nominal_predicate import supporting_verb_spans


def _clause(
    verb: str = "reached",
    lemma: str = "reach",
    noun: str = "agreement",
    prep: str = "with",
    *,
    attachment: str = "nmod",
    auxiliary: str = "",
    determiner: str = "an",
    adjective: str = "",
    gap: str = " ",
    tail: str = "",
    counterpart: str = "Apex",
):
    # A word key identifies the parent independent of insertions in the clause.
    specs = [("Meridian", "PROPN", "nsubj", verb)]
    if auxiliary:
        specs.append((auxiliary, "AUX", "aux", verb))
    specs.extend([(verb, "VERB", "root", ""), (determiner, "DET", "det", noun)])
    if adjective:
        specs.append((adjective, "ADJ", "amod", noun))
    specs.extend(
        [
            (noun, "NOUN", "obj", verb),
            (prep, "ADP", "case", counterpart),
            (counterpart, "PROPN", attachment, noun if attachment == "nmod" else verb),
        ]
    )
    if tail == "party":
        specs.extend([("and", "CCONJ", "cc", "Vega"), ("Vega", "PROPN", "conj", "Apex")])
    elif tail == "place":
        specs.extend([("in", "ADP", "case", "Paris"), ("Paris", "PROPN", "obl", verb)])
    elif tail == "clause":
        specs.append(("operating", "VERB", "acl", "Apex"))
    ids = {word: f"t{i}" for i, (word, *_) in enumerate(specs, 1)}
    text = ""
    words: list[EventEntityLinguisticToken] = []
    for word, pos, relation, parent in specs:
        if text:
            text += gap if word == prep else " "
        start = len(text)
        text += word
        words.append(
            EventEntityLinguisticToken(
                token_id=ids[word],
                sentence_id="s1",
                text=word,
                start=start,
                end=len(text),
                lemma=lemma if word == verb else word.casefold(),
                part_of_speech=pos,
                dependency_relation=relation,
                head_token_id=ids.get(parent),
            )
        )
    tokens = tuple(words)
    head = next(t for t in tokens if t.text == noun)
    inventory = build_constituent_candidate_inventory(
        event_id="AHE-001",
        source_text=text,
        tokens=tokens,
        event_expression_start=head.start,
        event_expression_end=head.end,
    )
    selection = select_source_grounded_constituents(
        event_id=inventory.event_id,
        source_text=text,
        inventory=inventory,
        trigger_head_start=head.start,
        trigger_head_end=head.end,
        tokens=tokens,
    )
    return text, tokens, head, inventory, selection


@pytest.mark.parametrize(
    ("verb", "lemma", "noun", "prep", "article"),
    [
        ("reached", "reach", "agreement", "with", "an"),
        ("made", "make", "decision", "about", "a"),
        ("made", "make", "contribution", "to", "a"),
        ("conducted", "conduct", "investigation", "into", "an"),
        ("filed", "file", "complaint", "against", "a"),
        ("issued", "issue", "warning", "to", "a"),
        ("paid", "pay", "visit", "to", "a"),
    ],
)
@pytest.mark.parametrize("attachment", ["nmod", "obl"])
def test_preserves_the_actual_action_and_complement(
    verb: str, lemma: str, noun: str, prep: str, article: str, attachment: str
) -> None:
    text, tokens, head, inventory, selection = _clause(
        verb, lemma, noun, prep, attachment=attachment, determiner=article
    )
    assert selection.status is SourceGroundedSelectionStatus.SELECTED
    assert selection.answer is not None
    subject, obj = (r.conjuncts[0].canonical_boundary for r in selection.realized_roles)
    assert subject.text == "Meridian"
    assert obj.text == f"{prep} Apex"
    entity = DecontextualizationEntityRef(
        entity_id="org_meridian",
        entity_kind="organization",
        canonical_name="Meridian",
        accepted_source_occurrences=(subject,),
    )
    result = build_decontextualized_proposition(
        event_id=inventory.event_id,
        source_text=text,
        source_text_sha256=inventory.source_text_sha256,
        tokens=tokens,
        inventory=inventory,
        answer=selection.answer,
        entities=(entity,),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert result.status is DecontextualizationStatus.PROPOSITION
    assert result.subject and result.subject.entity_ref == "org_meridian"
    assert result.relation_label == noun
    assert result.predicate_phrase and result.predicate_phrase.text == f"{verb} {article} {noun}"
    assert result.object and result.object.object_value == obj.text
    assert result.adjunct_qualifier is None


def test_modified_agreement_needs_two_exact_roles_and_only_one_trigger_owner() -> None:
    text, tokens, head, inventory, selection = _clause(adjective="provisional", determiner="a")
    verb_span = (tokens[1].start, tokens[1].end)
    noun_span = (head.start, head.end)
    assert not supporting_verb_spans(tokens, text, frozenset({verb_span}))
    assert supporting_verb_spans(tokens, text, frozenset({verb_span, noun_span})) == {verb_span}
    assert selection.answer is not None
    partial = selection.answer.model_copy(
        update={"selected_label_indexes": selection.answer.selected_label_indexes[:1]}
    )
    result = build_decontextualized_proposition(
        event_id=inventory.event_id,
        source_text=text,
        source_text_sha256=inventory.source_text_sha256,
        tokens=tokens,
        inventory=inventory,
        answer=partial,
        entities=(),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert result.hold_reason is DecontextualizationHoldReason.NOMINAL_ARGUMENT_MISMATCH


@pytest.mark.parametrize(
    "case",
    [
        _clause("rejected", "reject"),
        _clause("reviewed", "review"),
        _clause("discussed", "discuss"),
        _clause("denied", "deny"),
        _clause("considered", "consider"),
        _clause("obtained", "obtain", "copy", "of", determiner="a"),
        _clause("reach", auxiliary="may"),
        _clause(determiner="no"),
        _clause(gap=" secretly "),
        _clause(prep="in"),
        _clause(tail="party"),
        _clause(tail="place"),
        _clause(tail="clause"),
    ],
)
def test_does_not_inherit_a_party_from_an_unsafe_construction(
    case: tuple[
        str,
        tuple[EventEntityLinguisticToken, ...],
        EventEntityLinguisticToken,
        ConstituentCandidateInventory,
        SourceGroundedSelectionResult,
    ],
) -> None:
    _, _, _, _, selection = case
    assert selection.status is SourceGroundedSelectionStatus.EMPTY


@pytest.mark.parametrize("day", ["Monday", "April"])
def test_trailing_time_is_not_a_counterpart(day: str) -> None:
    text, tokens, head, inventory, selection = _clause(prep="on", counterpart=day)
    assert selection.answer is not None
    result = build_decontextualized_proposition(
        event_id=inventory.event_id,
        source_text=text,
        source_text_sha256=inventory.source_text_sha256,
        tokens=tokens,
        inventory=inventory,
        answer=selection.answer,
        entities=(),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert result.hold_reason is DecontextualizationHoldReason.UNSUPPORTED_TIME_PLACE
