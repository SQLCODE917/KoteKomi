"""Graph links from accepted roles, independent of parsing and review fixtures."""

from dataclasses import dataclass

import pytest
from kotekomi_application.knowledge_graph_retrieval import (
    KnowledgeGraphRetrievalError,
    KnowledgeGraphRetrievalFailureCode,
    build_knowledge_graph_retrieval_state,
)
from kotekomi_application.ports import AcceptedCanonicalRecord
from kotekomi_domain import (
    Actor,
    Assertion,
    AssertionStatus,
    AssertionType,
    AttributionBasis,
    EpistemicScope,
    Event,
    EvidenceTarget,
    Organization,
    SourceAuthority,
)
from kotekomi_domain.models import AssertionRelationSource

MAYA = Actor(id="act_maya", name="Maya")
ATLAS = Organization(id="org_atlas", name="Atlas")
LETTER = Event(
    id="evt_letter",
    name="sent",
    participant_actor_ids=(MAYA.id,),
    participant_organization_ids=(ATLAS.id,),
)
GATE = Event(
    id="evt_gate",
    name="opened",
    participant_actor_ids=(MAYA.id,),
    participant_organization_ids=(ATLAS.id,),
)


@dataclass
class Ledger:
    records: tuple[AcceptedCanonicalRecord, ...]

    def list_accepted_canonical_records(self) -> tuple[AcceptedCanonicalRecord, ...]:
        return (MAYA, ATLAS, *self.records)


def letter() -> Assertion:
    return Assertion(
        id="ast_sent",
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        epistemic_scope=EpistemicScope.SOURCE_REPORT,
        subject_entity_id=MAYA.id,
        predicate="sent",
        object_value="a letter",
        status=AssertionStatus.REPORTED,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        source_ids=("src_letter",),
        evidence_target_ids=("etg_sent",),
        provenance_activity_ids=("prv_letter",),
        qualifiers={
            "recipient_text": "Atlas",
            "recipient_id": ATLAS.id,
            "recipient_start": 10,
            "event_id": LETTER.id,
            "recipient_review_id": "ecr_letter",
            "polarity": "affirmed",
            "modality": "actual",
        },
    )


def opening() -> Assertion:
    return Assertion(
        id="ast_opened",
        assertion_type=AssertionType.REPORTED_OBSERVATION,
        epistemic_scope=EpistemicScope.SOURCE_REPORT,
        subject_value="Atlas and Maya",
        predicate="opened",
        object_value="the gate",
        status=AssertionStatus.REPORTED,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
        source_ids=("src_gate",),
        evidence_target_ids=("etg_opened",),
        provenance_activity_ids=("prv_gate",),
        qualifiers={
            "subject_ids": [ATLAS.id, MAYA.id],
            "event_id": GATE.id,
            "polarity": "affirmed",
            "modality": "actual",
        },
    )


def test_same_organization_different_roles_remain_on_distinct_assertions() -> None:
    other = Organization(id="org_other", name="Atlas")
    units, _, edges, _ = build_knowledge_graph_retrieval_state(
        Ledger((LETTER, GATE, letter(), opening(), other))
    )
    assert len(units) == 2 and len(edges) == 4
    assert {(e.source_node_id, e.edge_type, e.target_node_id) for e in edges} == {
        ("ast_sent", "assertion_subject", MAYA.id),
        ("ast_sent", "assertion_recipient", ATLAS.id),
        ("ast_opened", "assertion_subject", ATLAS.id),
        ("ast_opened", "assertion_subject", MAYA.id),
    }
    assert all(e.evidence_assertion_ids == (e.source_node_id,) for e in edges)


def test_joint_assertion_waits_for_accepted_event() -> None:
    ledger = Ledger((opening(),))
    assert not build_knowledge_graph_retrieval_state(ledger)[2]
    ledger.records += (GATE,)
    assert len(build_knowledge_graph_retrieval_state(ledger)[2]) == 2


def test_exclude_noncurrent_participants() -> None:
    previous = opening()
    replacement = previous.model_copy(
        update={
            "id": "ast_next",
            "supersedes_assertion_id": previous.id,
            "status": AssertionStatus.RETRACTED,
        }
    )
    pending = letter().model_copy(update={"status": AssertionStatus.PROPOSED})
    units, _, edges, _ = build_knowledge_graph_retrieval_state(
        Ledger((GATE, LETTER, previous, replacement, pending))
    )
    assert not units and not edges


@pytest.mark.parametrize("subjects", [[ATLAS.id, ATLAS.id], [MAYA.id, "org_other"], "Atlas", []])
def test_reject_invalid_joint_subjects(subjects: object) -> None:
    a = opening()
    malformed = a.model_copy(update={"qualifiers": {**a.qualifiers, "subject_ids": subjects}})
    with pytest.raises(KnowledgeGraphRetrievalError) as error:
        build_knowledge_graph_retrieval_state(Ledger((GATE, malformed)))
    assert error.value.code is KnowledgeGraphRetrievalFailureCode.INDEX_CORRUPT


def test_recipient_must_belong_to_the_named_event() -> None:
    different = LETTER.model_copy(update={"participant_organization_ids": ("org_other",)})
    with pytest.raises(KnowledgeGraphRetrievalError) as error:
        build_knowledge_graph_retrieval_state(Ledger((different, letter())))
    assert error.value.code is KnowledgeGraphRetrievalFailureCode.INDEX_CORRUPT


@pytest.mark.parametrize(
    "mode", ("qualified", "legacy", "pending", "retracted", "missing_evidence", "missing_publisher")
)
def test_graph_source_attribution_is_not_an_actor_or_participant(mode: str) -> None:
    text = "According to Atlas, officials adopted a policy"
    target = EvidenceTarget(
        id="etg_reported",
        source_id="src_reported",
        document_id="doc_reported",
        representation_id="rep_reported",
        text_view_id="tvw_reported",
        text_view_digest="a" * 64,
        start_char=0,
        end_char=len(text),
        exact_text=text,
        normalization_policy="exact-v1",
        node_ids=("nod_reported",),
    )

    def locator(value: str) -> AssertionRelationSource:
        start = text.index(value)
        return AssertionRelationSource(
            evidence_target_id=target.id,
            start_char=start,
            end_char=start + len(value),
            exact_text=value,
        )

    record = Assertion(
        id="ast_attributed",
        assertion_type=AssertionType.SOURCE_CLAIM,
        epistemic_scope=EpistemicScope.ATTRIBUTED_STATEMENT,
        subject_value="officials",
        subject_source=locator("officials"),
        relation_label="adopt",
        predicate="adopt",
        source_relation=locator("adopted"),
        object_value="a policy",
        literal_object_source=locator("a policy"),
        status=AssertionStatus.REPORTED,
        source_authority=SourceAuthority.SECONDARY,
        attribution_basis=AttributionBasis.REPORTED_BY_SOURCE,
        attributed_to_id=ATLAS.id,
        source_ids=(target.source_id,),
        evidence_target_ids=(target.id,),
        provenance_activity_ids=("prv_reported",),
    )
    if mode == "legacy":
        record = record.model_copy(
            update={
                "subject_source": None,
                "source_relation": None,
                "literal_object_source": None,
            }
        )
    elif mode in {"pending", "retracted"}:
        record = record.model_copy(
            update={
                "status": AssertionStatus.PROPOSED
                if mode == "pending"
                else AssertionStatus.RETRACTED,
            }
        )
    elif mode == "missing_publisher":
        record = record.model_copy(update={"attributed_to_id": "org_foreign"})
    ledger = Ledger((record,) if mode == "missing_evidence" else (record, target))
    if mode in {"missing_evidence", "missing_publisher"}:
        with pytest.raises(KnowledgeGraphRetrievalError) as error:
            build_knowledge_graph_retrieval_state(ledger)
        assert error.value.code is (
            KnowledgeGraphRetrievalFailureCode.EVIDENCE_MISSING
            if mode == "missing_evidence"
            else KnowledgeGraphRetrievalFailureCode.INDEX_CORRUPT
        )
        return
    units, _, edges, _ = build_knowledge_graph_retrieval_state(ledger)
    if mode != "qualified":
        assert not edges
        return
    assert len(units) == 1
    (edge,) = edges
    assert (edge.source_node_id, edge.edge_type, edge.target_node_id) == (
        record.id,
        "assertion_attribution",
        ATLAS.id,
    )
    assert edge.evidence_assertion_ids == (record.id,)
