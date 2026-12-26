"""IPI-04 captured-parse tests for the trigger time qualifier.

Positive and negative cases use real Stanza tokens captured from the stored IRA
acceptance run, sliced to the trigger's sentence with offsets re-based.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path

import pytest
from kotekomi_application.clause_content import ObjectComplementUnsupported, derive_clause_content
from kotekomi_application.event_construction_review import (
    EventConstructionReviewError,
    EventReviewPacket,
    ReportingOriginEvidence,
    validate_packet_bindings,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_time_qualifier import (
    TriggerTimeUnsupported,
    derive_trigger_arguments,
    derive_trigger_time_qualifier,
)

FIXTURES = Path(__file__).parent / "fixtures" / "ipi"


def _fixture(event_id: str) -> tuple[str, tuple[EventEntityLinguisticToken, ...], int, int]:
    payload = json.loads((FIXTURES / f"{event_id}.json").read_text(encoding="utf-8"))
    tokens = tuple(
        EventEntityLinguisticToken(
            token_id=row["token_id"],
            sentence_id=row["sentence_id"],
            text=row["text"],
            start=row["start"],
            end=row["end"],
            lemma=row["lemma"],
            part_of_speech=row["part_of_speech"],
            dependency_relation=row["dependency_relation"],
            head_token_id=row["head_token_id"],
        )
        for row in payload["tokens"]
    )
    return payload["sentence_text"], tokens, payload["trigger_start"], payload["trigger_end"]


def _derive(event_id: str):
    text, tokens, start, end = _fixture(event_id)
    return derive_trigger_time_qualifier(
        event_id=event_id,
        source_text=text,
        tokens=tokens,
        trigger_head_start=start,
        trigger_head_end=end,
    )


def test_year_adjunct_becomes_a_time_qualifier() -> None:
    """`in  2012` on `established` is one exact time expression."""
    qualifier = _derive("sge_c0ff4b58ad8962717514c9f3")
    assert qualifier is not None
    assert qualifier.exact_range.text == "in  2012"


def test_place_adjunct_stays_unsupported() -> None:
    """`in The New York Times` carries no temporal evidence."""
    with pytest.raises(TriggerTimeUnsupported):
        _derive("sge_9210fac53e77650e874eba68")


def test_instrumental_adjunct_stays_unsupported() -> None:
    """`with the firms ...` carries coordination and no time meaning."""
    with pytest.raises(TriggerTimeUnsupported):
        _derive("sge_1569c3a9d96f8f9c1ccf8495")


def test_event_without_a_plain_oblique_has_no_qualifier() -> None:
    """`That month` is parsed as `obl:unmarked`, which this rule leaves alone."""
    assert _derive("sge_e8d444a0222b3344ab28d1d8") is None


@pytest.mark.parametrize("load_json", [False, True])
def test_whitespace_only_qualifier_is_invalid(load_json: bool) -> None:
    from kotekomi_application.source_ranges import SourceRange
    from kotekomi_application.trigger_time_qualifier import TriggerTimeQualifier
    from pydantic import ValidationError

    payload = {"event_id": "sge_test", "exact_range": {"start": 0, "end": 2, "text": "  "}}
    with pytest.raises(ValidationError, match="requires text"):
        if load_json:
            TriggerTimeQualifier.model_validate_json(json.dumps(payload))
        else:
            TriggerTimeQualifier(
                event_id="sge_test", exact_range=SourceRange(start=0, end=2, text="  ")
            )


@pytest.mark.parametrize("mutation", ["bounds", "text", "trigger"])
def test_invalid_source_binding_fails_explicitly(mutation: str) -> None:
    text, tokens, start, end = _fixture("sge_c0ff4b58ad8962717514c9f3")
    if mutation == "bounds":
        tokens = (
            *tokens[:-1],
            EventEntityLinguisticToken.model_validate(
                {**tokens[-1].model_dump(), "start": len(text) + 1, "end": len(text) + 2}
            ),
        )
    elif mutation == "text":
        tokens = (
            EventEntityLinguisticToken.model_validate(
                {**tokens[0].model_dump(), "text": "X" * len(tokens[0].text)}
            ),
            *tokens[1:],
        )
    else:
        start, end = -1, 0
    with pytest.raises(ValueError, match="source") as failure:
        derive_trigger_time_qualifier(
            event_id="sge_c0ff4b58ad8962717514c9f3",
            source_text=text,
            tokens=tokens,
            trigger_head_start=start,
            trigger_head_end=end,
        )
    assert not isinstance(failure.value, TriggerTimeUnsupported)


def _synthetic_time(
    source: str, specs: tuple[tuple[str, str, str | None], ...]
) -> tuple[EventEntityLinguisticToken, ...]:
    tokens: list[EventEntityLinguisticToken] = []
    cursor = 0
    for i, (word, relation, head) in enumerate(specs, 1):
        start = source.index(word, cursor)
        cursor = start + len(word)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word,
                start=start,
                end=cursor,
                lemma=word.casefold(),
                part_of_speech="NUM" if word.isdigit() else "NOUN",
                dependency_relation=relation,
                head_token_id=head,
            )
        )
    return tuple(tokens)


@pytest.mark.parametrize(
    "case", ("modal", "date", "place", "wrong_attachment", "wrong_marker", "competing")
)
def test_reported_origin_does_not_supply_time_place_or_identity(case: str) -> None:
    marker = "Referring" if case == "wrong_marker" else "According"
    carrier = f"{marker} to Gazette"
    text = f"{carrier}, delegates might not object"
    specs: tuple[tuple[str, str, str | None], ...] = (
        (marker, "case", "t3"),
        ("to", "fixed", "t1"),
        ("Gazette", "obl", "t10" if case == "wrong_attachment" else "t8"),
        (",", "punct", "t3"),
        ("delegates", "nsubj", "t8"),
        ("might", "aux", "t8"),
        ("not", "advmod", "t8"),
        ("object", "root", None),
    )
    if case == "date":
        text += " in 2024"
        specs += (("in", "case", "t10"), ("2024", "obl", "t8"))
    elif case == "place":
        text += " in Boise"
        specs += (("in", "case", "t10"), ("Boise", "obl", "t8"))
    elif case == "wrong_attachment":
        text += " and abstain"
        specs += (("and", "cc", "t10"), ("abstain", "conj", "t8"))
    elif case == "competing":
        second = "According to Bulletin, "
        text = second + text
        specs = (
            ("According", "case", "t3"),
            ("to", "fixed", "t1"),
            ("Bulletin", "obl", "t12"),
            (",", "punct", "t3"),
            ("According", "case", "t7"),
            ("to", "fixed", "t5"),
            ("Gazette", "obl", "t12"),
            (",", "punct", "t7"),
            ("delegates", "nsubj", "t12"),
            ("might", "aux", "t12"),
            ("not", "advmod", "t12"),
            ("object", "root", None),
        )
    tokens = tuple(
        token.model_copy(update={"part_of_speech": "PROPN"})
        if token.text in {"Gazette", "Bulletin", "Boise"}
        else token
        for token in _synthetic_time(text, specs)
    )
    head = next(token for token in tokens if token.text == "object")

    def derive(*, inspect_reporting_carrier: bool):
        return derive_trigger_arguments(
            event_id="sge_test",
            source_text=text,
            tokens=tokens,
            trigger_head_start=head.start,
            trigger_head_end=head.end,
            inspect_reporting_carrier=inspect_reporting_carrier,
        )

    if case != "wrong_attachment":
        with pytest.raises(TriggerTimeUnsupported):
            derive(inspect_reporting_carrier=False)
    if case in {"place", "wrong_marker", "competing"}:
        with pytest.raises(TriggerTimeUnsupported):
            derive(inspect_reporting_carrier=True)
        return
    arguments = derive(inspect_reporting_carrier=True)
    if case == "wrong_attachment":
        assert arguments.reporting_carrier is None and arguments.time is None
        return
    assert arguments.reporting_carrier is not None
    assert arguments.reporting_carrier.text == text[: len(carrier)] == carrier
    assert arguments.reporting_carrier.end < text.index("might not")
    assert (arguments.time.exact_range.text if arguments.time else None) == (
        "in 2024" if case == "date" else None
    )


@pytest.mark.parametrize(
    ("source", "specs", "expected"),
    [
        (
            "met in  2012.",
            (
                ("met", "root", None),
                ("in", "case", "t3"),
                ("2012", "obl", "t1"),
                (".", "punct", "t3"),
            ),
            "in  2012",
        ),
        (
            "met Prior to the dispute,",
            (
                ("met", "root", None),
                ("Prior", "case", "t5"),
                ("to", "fixed", "t2"),
                ("the", "det", "t5"),
                ("dispute", "obl", "t1"),
                (",", "punct", "t5"),
            ),
            "Prior to the dispute",
        ),
    ],
)
def test_supported_time_keeps_characters_and_excludes_trailing_punctuation(
    source: str, specs: tuple[tuple[str, str, str | None], ...], expected: str
) -> None:
    tokens = _synthetic_time(source, specs)
    result = derive_trigger_time_qualifier(
        event_id="sge_time",
        source_text=source,
        tokens=tokens,
        trigger_head_start=0,
        trigger_head_end=3,
    )
    assert result is not None
    assert result.exact_range.text == expected
    assert source[result.exact_range.start : result.exact_range.end] == expected


@pytest.mark.parametrize(
    ("source", "specs", "reason"),
    [
        (
            "met in 2012 and 2013",
            (
                ("met", "root", None),
                ("in", "case", "t3"),
                ("2012", "obl", "t1"),
                ("and", "cc", "t5"),
                ("2013", "conj", "t3"),
            ),
            "cannot represent",
        ),
        (
            "met after they left",
            (
                ("met", "root", None),
                ("after", "case", "t4"),
                ("they", "nsubj", "t4"),
                ("left", "obl", "t1"),
            ),
            "cannot represent",
        ),
        (
            "met in 2012 at noon",
            (
                ("met", "root", None),
                ("in", "case", "t3"),
                ("2012", "obl", "t1"),
                ("at", "case", "t5"),
                ("noon", "obl", "t1"),
            ),
            "more than one oblique",
        ),
    ],
)
def test_unsupported_obliques_remain_held(
    source: str, specs: tuple[tuple[str, str, str | None], ...], reason: str
) -> None:
    with pytest.raises(TriggerTimeUnsupported, match=reason):
        derive_trigger_time_qualifier(
            event_id="sge_time",
            source_text=source,
            tokens=_synthetic_time(source, specs),
            trigger_head_start=0,
            trigger_head_end=3,
        )


@pytest.fixture
def packet_with_time_qualifier() -> EventReviewPacket:
    text = "met in 2012"
    digest = hashlib.sha256(text.encode()).hexdigest()
    return EventReviewPacket(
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
        trigger_start=0,
        trigger_end=3,
        relation_label="meet",
        subject_start=None,
        subject_end=None,
        subject_text=None,
        object_start=None,
        object_end=None,
        object_text=None,
        statement_start=0,
        statement_end=len(text),
        candidates=(),
        accepted_identity_ids=(),
        required_decisions=(),
        hold_reason=None,
        existing_review_id=None,
        evidence_target_id=None,
        time_qualifier_start=4,
        time_qualifier_end=11,
        time_qualifier_text="in 2012",
    )


def test_packet_rejects_a_changed_source_text(
    packet_with_time_qualifier: EventReviewPacket,
) -> None:
    packet = packet_with_time_qualifier
    validate_packet_bindings(packet)
    changed = replace(packet, source_text=packet.source_text + ".")
    with pytest.raises(EventConstructionReviewError, match="packet source text digest"):
        validate_packet_bindings(changed)


def test_packet_time_bindings_require_complete_fields_and_statement_coverage(
    packet_with_time_qualifier: EventReviewPacket,
) -> None:
    packet = packet_with_time_qualifier
    validate_packet_bindings(packet)
    for invalid in (
        replace(packet, time_qualifier_start=None),
        replace(packet, time_qualifier_end=None),
        replace(packet, time_qualifier_text=None),
    ):
        with pytest.raises(EventConstructionReviewError, match="both coordinates and its text"):
            validate_packet_bindings(invalid)
    with pytest.raises(EventConstructionReviewError, match="must cover the time qualifier"):
        validate_packet_bindings(replace(packet, statement_end=3))
    with pytest.raises(EventConstructionReviewError, match="does not match the source text"):
        validate_packet_bindings(replace(packet, time_qualifier_text="in 2013"))
    with pytest.raises(EventConstructionReviewError, match="non-whitespace text"):
        validate_packet_bindings(replace(packet, time_qualifier_text=" " * 7))


def test_announcement_time_requires_connected_modifiers() -> None:
    source = "The following month we announce that orders resume"
    tokens = _synthetic_time(
        source,
        (
            ("The", "det", "t3"),
            ("following", "amod", "t3"),
            ("month", "obl:unmarked", "t5"),
            ("we", "nsubj", "t5"),
            ("announce", "root", None),
            ("that", "mark", "t8"),
            ("orders", "nsubj", "t8"),
            ("resume", "ccomp", "t5"),
        ),
    )
    start = source.index("announce")

    def derive(words: tuple[EventEntityLinguisticToken, ...]):
        return derive_trigger_time_qualifier(
            event_id="AHE-001",
            source_text=source,
            tokens=words,
            trigger_head_start=start,
            trigger_head_end=start + len("announce"),
        )

    result = derive(tokens)
    assert result is not None and result.exact_range.text == "The following month"
    disconnected = tokens[1].model_copy(update={"head_token_id": "t4"})
    with pytest.raises(TriggerTimeUnsupported):
        derive((tokens[0], disconnected, *tokens[2:]))


def _relative_case(marker: str) -> tuple[str, list[EventEntityLinguisticToken]]:
    source = f"{marker} counsel  responded, Mira threatened to close the depot."
    tokens = list(
        _synthetic_time(
            source,
            (
                (marker, "mark", "t3"),
                ("counsel", "nsubj", "t3"),
                ("responded", "advcl", "t6"),
                (",", "punct", "t3"),
                ("Mira", "nsubj", "t6"),
                ("threatened", "root", None),
                ("to", "mark", "t8"),
                ("close", "xcomp", "t6"),
                ("the", "det", "t10"),
                ("depot", "obj", "t8"),
                (".", "punct", "t6"),
            ),
        )
    )
    for index, part, lemma in (
        (0, "SCONJ", marker.casefold()),
        (2, "VERB", "respond"),
        (3, "PUNCT", ","),
        (5, "VERB", "threaten"),
        (7, "VERB", "close"),
        (10, "PUNCT", "."),
    ):
        tokens[index] = tokens[index].model_copy(update={"part_of_speech": part, "lemma": lemma})
    return source, tokens


@pytest.mark.parametrize("marker", ["After", "Before"])
def test_relative_time_keeps_its_source_words_and_governed_object(marker: str) -> None:
    source, tokens = _relative_case(marker)
    head = tokens[5]
    arguments = derive_trigger_arguments(
        event_id="sge_relative",
        source_text=source,
        tokens=tuple(tokens),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert arguments.time is not None
    assert arguments.time.exact_range.text == source[: tokens[3].start]
    assert arguments.time.exact_range.text == f"{marker} counsel  responded"
    assert arguments.relative_time_clause_head_id == tokens[2].token_id
    clause = derive_clause_content(
        source_text=source,
        tokens=tuple(tokens),
        trigger_span=(head.start, head.end),
        relative_time_clause_head_id=arguments.relative_time_clause_head_id,
    )
    assert clause is not None and clause.phrase.text == "to close the depot"


@pytest.mark.parametrize(
    "shape",
    [
        "conditional",
        "foreign",
        "competing",
        "wrong_marker",
        "foreign_subject",
        "overlapping_separator",
    ],
)
def test_relative_time_does_not_discharge_an_unverified_clause(shape: str) -> None:
    source, tokens = _relative_case("If" if shape == "conditional" else "After")
    head = tokens[5]
    if shape == "foreign":
        tokens[2] = tokens[2].model_copy(update={"sentence_id": "s2"})
    elif shape == "competing":
        tokens[9] = tokens[9].model_copy(
            update={"dependency_relation": "advcl", "head_token_id": "t6"}
        )
    elif shape == "wrong_marker":
        tokens[0] = tokens[0].model_copy(update={"dependency_relation": "case"})
    elif shape == "foreign_subject":
        tokens[4] = tokens[4].model_copy(update={"sentence_id": "s2"})
    elif shape == "overlapping_separator":
        tokens[2] = tokens[2].model_copy(update={"text": "responded,", "end": tokens[3].end})
    if shape in {"foreign", "foreign_subject"}:
        with pytest.raises(TriggerTimeUnsupported, match="crosses a sentence boundary"):
            derive_trigger_arguments(
                event_id="sge_relative",
                source_text=source,
                tokens=tuple(tokens),
                trigger_head_start=head.start,
                trigger_head_end=head.end,
            )
        return
    arguments = derive_trigger_arguments(
        event_id="sge_relative",
        source_text=source,
        tokens=tuple(tokens),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert arguments.time is None
    assert arguments.relative_time_clause_head_id is None
    with pytest.raises(ObjectComplementUnsupported):
        derive_clause_content(
            source_text=source,
            tokens=tuple(tokens),
            trigger_span=(head.start, head.end),
            relative_time_clause_head_id=arguments.relative_time_clause_head_id,
        )


def test_relative_time_keeps_modal_governor_outside_supported_action() -> None:
    source = "After counsel responded, Mira might threaten to close the depot."
    tokens = list(
        _synthetic_time(
            source,
            (
                ("After", "mark", "t3"),
                ("counsel", "nsubj", "t3"),
                ("responded", "advcl", "t7"),
                (",", "punct", "t3"),
                ("Mira", "nsubj", "t7"),
                ("might", "aux", "t7"),
                ("threaten", "root", None),
                ("to", "mark", "t9"),
                ("close", "xcomp", "t7"),
                ("the", "det", "t11"),
                ("depot", "obj", "t9"),
                (".", "punct", "t7"),
            ),
        )
    )
    for index, part in (
        (0, "SCONJ"),
        (2, "VERB"),
        (3, "PUNCT"),
        (5, "AUX"),
        (6, "VERB"),
        (8, "VERB"),
    ):
        tokens[index] = tokens[index].model_copy(update={"part_of_speech": part})
    head = tokens[6]
    arguments = derive_trigger_arguments(
        event_id="sge_modal",
        source_text=source,
        tokens=tuple(tokens),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert arguments.time is not None
    assert arguments.relative_time_clause_head_id == tokens[2].token_id
    with pytest.raises(ObjectComplementUnsupported, match="one independent governing action"):
        derive_clause_content(
            source_text=source,
            tokens=tuple(tokens),
            trigger_span=(head.start, head.end),
            relative_time_clause_head_id=arguments.relative_time_clause_head_id,
        )


def test_relative_time_rejects_shifted_source_tokens() -> None:
    source, tokens = _relative_case("After")
    with pytest.raises(ValueError, match="token text disagrees"):
        derive_trigger_arguments(
            event_id="sge_relative",
            source_text="X" + source,
            tokens=tuple(tokens),
            trigger_head_start=tokens[5].start,
            trigger_head_end=tokens[5].end,
        )


def test_unrelated_earlier_clause_stays_out_of_the_governing_statement() -> None:
    source, tokens = _relative_case("After")
    for i in range(4):
        tokens[i] = tokens[i].model_copy(update={"sentence_id": "s2"})
    tokens[2] = tokens[2].model_copy(update={"dependency_relation": "root", "head_token_id": None})
    head = tokens[5]
    arguments = derive_trigger_arguments(
        event_id="sge_relative",
        source_text=source,
        tokens=tuple(tokens),
        trigger_head_start=head.start,
        trigger_head_end=head.end,
    )
    assert arguments.time is None and arguments.relative_time_clause_head_id is None
    clause = derive_clause_content(
        source_text=source,
        tokens=tuple(tokens),
        trigger_span=(head.start, head.end),
        relative_time_clause_head_id=arguments.relative_time_clause_head_id,
    )
    assert clause is not None and clause.phrase.text == "to close the depot"


def test_origin_detail_does_not_unlock_review_and_rejects_mismatched_bindings(
    packet_with_time_qualifier: EventReviewPacket,
) -> None:
    source = "According to Gazette, Nora may not object in 2012"
    digest = hashlib.sha256(source.encode()).hexdigest()

    def exact(value: str) -> SourceRange:
        start = source.index(value)
        return SourceRange(start=start, end=start + len(value), text=value)

    carrier = exact("According to Gazette")
    clause = exact("Nora may not object in 2012")
    time = exact("in 2012")
    trigger = exact("object")
    evidence = ReportingOriginEvidence(
        split_id="tss_fixture",
        source_segment_id="seg_fixture",
        source_text_sha256=digest,
        linguistic_trace_id="xst_fixture",
        support_evidence_target_id="etg_fixture",
        mention_candidate_id="mnc_fixture",
        mention_interpretation_id="mit_fixture",
        origin=exact("Gazette"),
        carrier=carrier,
        governed_clause=clause,
        support=exact(source),
    )
    packet = replace(
        packet_with_time_qualifier,
        source_text=source,
        source_text_sha256=digest,
        text_view_digest=digest,
        trigger_start=trigger.start,
        trigger_end=trigger.end,
        statement_start=clause.start,
        statement_end=clause.end,
        relation_label="object",
        time_qualifier_start=time.start,
        time_qualifier_end=time.end,
        time_qualifier_text=time.text,
        reporting_carrier=carrier,
        reporting_origin_evidence=evidence,
        hold_reason="attribution_unresolved",
    )
    validate_packet_bindings(packet)
    with pytest.raises(
        EventConstructionReviewError, match="independently resolved reporting attribution"
    ):
        packet.require_resolved_scope()
    for invalid in (
        replace(packet, reporting_carrier=None),
        replace(packet, hold_reason=None),
        replace(packet, existing_review_id="review_fixture"),
        replace(
            packet,
            reporting_origin_evidence=evidence.model_copy(update={"source_text_sha256": "0" * 64}),
        ),
        replace(
            packet, reporting_origin_evidence=evidence.model_copy(update={"origin": exact("Nora")})
        ),
        replace(
            packet,
            reporting_origin_evidence=evidence.model_copy(
                update={"governed_clause": exact("Nora may not")}
            ),
        ),
    ):
        with pytest.raises(EventConstructionReviewError, match="Reporting origin evidence"):
            validate_packet_bindings(invalid)
