from __future__ import annotations

import pytest
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    DiscourseRole,
    Referentiality,
)
from kotekomi_application.source_name_admission import (
    InterpretedSourceMention,
    SourceNameAdmissionReason,
    evaluate_source_name_admission,
)


def _mention(
    source: str,
    text: str,
    *,
    candidate_id: str,
    occurrence: int = 0,
    kind: ContextualKind = ContextualKind.PERSON,
    role: DiscourseRole = DiscourseRole.ACTOR,
) -> InterpretedSourceMention:
    start = [index for index in range(len(source)) if source.startswith(text, index)][occurrence]
    return InterpretedSourceMention(
        candidate_id=candidate_id,
        source_segment_id="seg_release",
        start=start,
        end=start + len(text),
        text=text,
        referentiality=Referentiality.SPECIFIC_ENTITY,
        contextual_kind=kind,
        discourse_role=role,
    )


def test_holds_appositive_job_title_but_keeps_the_preceding_person_name() -> None:
    source = "said Jamie Gade, Social Determinants of Health Coordinator."
    name = _mention(source, "Jamie Gade", candidate_id="mnc_name")
    title = _mention(
        source,
        "Social Determinants of Health Coordinator",
        candidate_id="mnc_title",
        role=DiscourseRole.MODIFIER,
    )

    name_result = evaluate_source_name_admission(
        source_text=source, candidate=name, mentions=(name, title)
    )
    title_result = evaluate_source_name_admission(
        source_text=source, candidate=title, mentions=(name, title)
    )

    assert name_result.admitted is True
    assert name_result.reason is SourceNameAdmissionReason.EXACT_NAME
    assert title_result.admitted is False
    assert title_result.reason is SourceNameAdmissionReason.APPOSITIVE_ROLE


def test_holds_a_combined_person_and_title_span_but_keeps_the_nested_name() -> None:
    source = "said Jamie Gade, Social Determinants of Health Coordinator."
    name = _mention(source, "Jamie Gade", candidate_id="mnc_name")
    combined = _mention(
        source,
        "Jamie Gade, Social Determinants of Health Coordinator",
        candidate_id="mnc_combined",
    )

    name_result = evaluate_source_name_admission(
        source_text=source, candidate=name, mentions=(name, combined)
    )
    combined_result = evaluate_source_name_admission(
        source_text=source, candidate=combined, mentions=(name, combined)
    )

    assert name_result.admitted is True
    assert combined_result.admitted is False
    assert combined_result.reason is SourceNameAdmissionReason.COMPOSITE_PERSON_SPAN


def test_keeps_two_comma_separated_people_when_both_are_participants() -> None:
    source = "Jamie Gade, Morgan Lee joined the meeting."
    first = _mention(source, "Jamie Gade", candidate_id="mnc_first")
    second = _mention(
        source,
        "Morgan Lee",
        candidate_id="mnc_second",
        role=DiscourseRole.PARTICIPANT,
    )

    result = evaluate_source_name_admission(
        source_text=source, candidate=second, mentions=(first, second)
    )

    assert result.admitted is True
    assert result.reason is SourceNameAdmissionReason.EXACT_NAME


@pytest.mark.parametrize(
    ("source", "text"),
    (
        ("healthyjoco.substack.com", "healthyjoco"),
        ("healthyjoco@johnsoncountyiowa.gov", "healthyjoco"),
        ("Visit https://healthyjoco.com.", "healthyjoco"),
        ("Visit johnsoncountyiowa.gov.", "johnsoncountyiowa.gov"),
    ),
)
def test_holds_names_embedded_in_web_or_email_addresses(source: str, text: str) -> None:
    candidate = _mention(
        source,
        text,
        candidate_id="mnc_address",
        kind=ContextualKind.ORGANIZATION,
        role=DiscourseRole.MODIFIER,
    )

    result = evaluate_source_name_admission(
        source_text=source, candidate=candidate, mentions=(candidate,)
    )

    assert result.admitted is False
    assert result.reason is SourceNameAdmissionReason.ADDRESS_FRAGMENT


def test_keeps_the_same_name_when_it_is_not_inside_an_address() -> None:
    source = "HealthyJoCo invites all community members."
    candidate = _mention(
        source,
        "HealthyJoCo",
        candidate_id="mnc_healthyjoco",
        kind=ContextualKind.ORGANIZATION,
        role=DiscourseRole.ACTOR,
    )

    result = evaluate_source_name_admission(
        source_text=source, candidate=candidate, mentions=(candidate,)
    )

    assert result.admitted is True
    assert result.reason is SourceNameAdmissionReason.EXACT_NAME


def test_rejects_a_candidate_that_does_not_replay_the_source() -> None:
    candidate = InterpretedSourceMention(
        candidate_id="mnc_invalid",
        source_segment_id="seg_release",
        start=0,
        end=5,
        text="Jamie",
        referentiality=Referentiality.SPECIFIC_ENTITY,
        contextual_kind=ContextualKind.PERSON,
        discourse_role=DiscourseRole.ACTOR,
    )

    with pytest.raises(ValueError, match="authoritative characters"):
        evaluate_source_name_admission(
            source_text="Gade", candidate=candidate, mentions=(candidate,)
        )
