"""Titled subjects preserve the whole phrase and one exact reviewed occurrence."""

from datetime import UTC, datetime

import pytest
from kotekomi_application import (
    AssertionConstructionInputs,
    EventEntityLinguisticToken,
    EventEntityReferences,
    ReferenceResolution,
    SourceRange,
    build_constituent_candidate_inventory,
    compose_event_from_resolution,
)
from kotekomi_application.decontextualization_composition import DecontextualizationEntityRef
from kotekomi_domain import AssertionType, AttributionBasis, SourceAuthority


def _compose(title: str, name: str, *occurrences: str, gap: str = " ", stacked: bool = False):
    # Stanza attaches the prefix to the first name; further names are flat.
    text = f"{title}{gap}{name} proposed having no regular supper."
    words = name.split()
    root = len(words) + 2
    rows = [
        (title, "PROPN", "nmod:desc", 2),
        (words[0], "PROPN", "nsubj", root),
        *((word, "PROPN", "nmod:desc" if stacked else "flat", 2) for word in words[1:]),
        ("proposed", "VERB", "root", 0),
        ("having", "VERB", "xcomp", root),
        ("no", "DET", "det", root + 4),
        ("regular", "ADJ", "amod", root + 4),
        ("supper", "NOUN", "obj", root + 1),
        (".", "PUNCT", "punct", root),
    ]
    items: list[EventEntityLinguisticToken] = []
    end = 0
    for i, (word, pos, relation, parent) in enumerate(rows, 1):
        start = text.index(word, end)
        end = start + len(word)
        items.append(
            EventEntityLinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word,
                lemma="propose" if word == "proposed" else word,
                part_of_speech=pos,
                dependency_relation=relation,
                head_token_id=f"t{parent}" if parent else None,
                start=start,
                end=end,
            )
        )
    tokens = tuple(items)
    trigger = tokens[root - 1]
    inventory = build_constituent_candidate_inventory(
        event_id="AHE-001",
        source_text=text,
        tokens=tokens,
        event_expression_start=trigger.start,
        event_expression_end=trigger.end,
    )
    refs = tuple(
        DecontextualizationEntityRef(
            entity_id=f"act_subject{i}",
            entity_kind="actor",
            canonical_name=word,
            accepted_source_occurrences=(
                SourceRange(start=text.index(word), end=text.index(word) + len(word), text=word),
            ),
        )
        for i, word in enumerate(occurrences)
    )
    return compose_event_from_resolution(
        event_id=inventory.event_id,
        source_text=text,
        source_text_sha256=inventory.source_text_sha256,
        inventory=inventory,
        tokens=tokens,
        trigger_head_start=trigger.start,
        trigger_head_end=trigger.end,
        resolution=ReferenceResolution(
            references=EventEntityReferences(entities=refs, subject_value_authorizations=()),
            diagnostics=(),
        ),
        assertion_inputs=AssertionConstructionInputs(
            predicate_by_label={"propose": "proposed"},
            identity_by_entity={ref.entity_id: ref.entity_id for ref in refs},
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            source_id="src_title",
            evidence_target_id="etg_title",
            constructed_at=datetime(2026, 12, 14, tzinfo=UTC),
        ),
    )


@pytest.mark.parametrize(
    ("title", "name", "occurrence"),
    [
        ("Mrs.", "Weston", "Mrs. Weston"),
        ("Mrs.", "Weston", "Weston"),
        ("Mr", "Lin", "Mr Lin"),
        ("Dr.", "Ana Lin", "Ana Lin"),
        ("Ms.", "Ana Lin", "Ms. Ana Lin"),
    ],
)
def test_whole_subject_with_either_exact_occurrence(title: str, name: str, occurrence: str) -> None:
    result = _compose(title, name, occurrence)
    assert result.assertion is not None, result.hold_reason
    subject = f"{title} {name}"
    assert result.supporting_subject_span == SourceRange(start=0, end=len(subject), text=subject)
    assert result.assertion.subject_entity_id == "act_subject0"
    assert result.assertion.predicate == "proposed"
    assert result.assertion.object_value == "having no regular supper"


@pytest.mark.parametrize(
    "occurrences",
    [("Dr.",), ("Ana",), ("Lin",), ("Dr. Ana",), ("Ana Lin", "Dr. Ana Lin"), ("Ana Lin", "Lin")],
)
def test_partial_or_conflicting_identity_stays_held(occurrences: tuple[str, ...]) -> None:
    assert _compose("Dr.", "Ana Lin", *occurrences).hold_reason == "subject_unavailable"


def test_disconnected_stacked_and_unknown_titles_stay_held() -> None:
    assert _compose("Dr.", "Lin", "Lin", gap=" and ").hold_reason == "selection_gap"
    assert _compose("Dr.", "Ana Lin", "Ana Lin", stacked=True).hold_reason == "selection_gap"
    assert _compose("Ltd.", "Lin", "Lin").hold_reason == "selection_gap"


def test_review_refuses_partial_and_unrelated_names_before_writing() -> None:
    import hashlib
    from dataclasses import replace
    from unittest.mock import Mock

    from kotekomi_application.event_construction_review import (
        EventConstructionDecisionInput,
        EventConstructionReviewError,
        EventReviewPacket,
        ReviewCandidateIdentity,
        record_event_construction_decision,
        validate_packet_bindings,
    )
    from kotekomi_application.hybrid_entity_grounding import EntityGroundingEligibilityStatus
    from kotekomi_domain import IdentityOccurrenceKind

    text = "Dr. Ana Lin met Lin."
    digest = hashlib.sha256(text.encode()).hexdigest()
    candidates = tuple(
        ReviewCandidateIdentity(
            start=start,
            end=end,
            exact_text=text[start:end],
            alternatives=(),
            eligibility=EntityGroundingEligibilityStatus.ELIGIBLE,
            subject_role=is_subject,
        )
        for start, end, is_subject in (
            (0, 11, True),
            (4, 11, True),
            (0, 3, False),
            (8, 11, False),
            (16, 19, False),
        )
    )
    packet = EventReviewPacket(
        ingestion_run_id="igr_fixture",
        event_id="sge_fixture",
        paragraph_node_id="nod_fixture",
        representation_id="rep_fixture",
        text_view_id="tvw_fixture",
        text_view_digest=digest,
        source_text_sha256=digest,
        token_artifact_sha256="a" * 64,
        source_id="src_fixture",
        document_id="doc_fixture",
        node_start_char=0,
        source_text=text,
        trigger_start=12,
        trigger_end=15,
        relation_label="meet",
        subject_start=0,
        subject_end=11,
        subject_text="Dr. Ana Lin",
        subject_name_start=4,
        object_start=16,
        object_end=19,
        object_text="Lin",
        statement_start=0,
        statement_end=19,
        candidates=candidates,
        accepted_identity_ids=(),
        required_decisions=(),
        hold_reason=None,
        existing_review_id=None,
        evidence_target_id=None,
    )
    validate_packet_bindings(packet)
    with pytest.raises(EventConstructionReviewError, match="complete subject"):
        validate_packet_bindings(replace(packet, statement_start=4))
    with pytest.raises(EventConstructionReviewError, match="disagrees"):
        validate_packet_bindings(replace(packet, subject_name_start=8))

    ledger = Mock()
    for c in candidates[2:]:
        decision = EventConstructionDecisionInput(
            candidate_start=c.start,
            candidate_end=c.end,
            exact_text=c.exact_text,
            identity_kind=IdentityOccurrenceKind.ACTOR,
            identity_decision="new_identity",
            identity_name=c.exact_text,
            existing_identity_id=None,
            predicate="met",
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            reviewer="fixture",
        )
        with pytest.raises(EventConstructionReviewError, match="complete subject name"):
            record_event_construction_decision(
                packet, decision, ledger, now=datetime(2026, 12, 14, tzinfo=UTC)
            )
    assert not ledger.mock_calls
