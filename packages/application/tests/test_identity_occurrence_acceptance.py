"""Tests for R20 identity-occurrence proposal and atomic acceptance."""

from __future__ import annotations

import hashlib
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from kotekomi_application import (
    GroundingCandidate,
    IdentityOccurrenceHold,
    IdentityOccurrenceHoldReason,
    IdentityOccurrenceProposalInput,
    IngestedGroundingCandidate,
    SourceRange,
    accept_identity_occurrence,
    propose_identity_occurrence,
)
from kotekomi_application.hybrid_entity_grounding import (
    EntityGroundingEligibilityStatus,
    EntityLinkCandidate,
    EntityLinkCandidateKind,
    LinkedEntityClassEvidence,
)
from kotekomi_application.identity_occurrence_acceptance import (
    SourceSubjectReviewOption,
    propose_reviewed_identity_occurrence,
)
from kotekomi_domain import (
    Actor,
    Document,
    DocumentNode,
    DocumentRepresentation,
    DocumentRepresentationBundle,
    EvidenceTarget,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    Organization,
    ParseQualityReport,
    ProposedChange,
    ProvenanceActivity,
    RepresentationAnalyzability,
    ReviewStatus,
    TextView,
    TextViewKind,
    canonical_representation_digest,
)

NOW = datetime(2026, 10, 30, tzinfo=UTC)
TEXT = "Mira greeted Tomas."
REP_ID = "rep_r20"
TVW_ID = "tvw_r20"
NOD_ID = "nod_r20"
DOC_ID = "doc_r20"
SOURCE_ID = "src_r20"


def _bundle() -> DocumentRepresentationBundle:
    text_view = TextView(
        id=TVW_ID,
        representation_id=REP_ID,
        kind=TextViewKind.LOGICAL,
        content_digest=hashlib.sha256(TEXT.encode()).hexdigest(),
        text=TEXT,
        normalization_policy="utf8_identity_v1",
    )
    node = DocumentNode(
        id=NOD_ID,
        representation_id=REP_ID,
        node_type="document",
        order_index=0,
        text_view_id=TVW_ID,
        start_char=0,
        end_char=len(TEXT),
    )
    quality_report = ParseQualityReport(
        id="pqr_r20",
        representation_id=REP_ID,
        metric_values={"text_char_count": len(TEXT)},
        analyzability=RepresentationAnalyzability.ACCEPTABLE,
    )
    template = DocumentRepresentation(
        id=REP_ID,
        document_id=DOC_ID,
        parser_name="test",
        parser_version="1",
        parser_config_digest="a" * 64,
        processing_task_fingerprint_id="ptf_r20",
        input_blob_digest="b" * 64,
        canonical_output_digest="0" * 64,
        created_at=NOW,
    )
    representation = template.model_copy(
        update={
            "canonical_output_digest": canonical_representation_digest(
                template,
                text_views=(text_view,),
                nodes=(node,),
                edges=(),
                source_regions=(),
                quality_report=quality_report,
            )
        }
    )
    return DocumentRepresentationBundle(
        representation=representation,
        text_views=(text_view,),
        nodes=(node,),
        quality_report=quality_report,
    )


class _Ledger:
    def __init__(self) -> None:
        self.actors: dict[str, Actor] = {}
        self.organizations: dict[str, Organization] = {}
        self.evidence_targets: dict[str, EvidenceTarget] = {}
        self.occurrences: dict[str, IdentityOccurrence] = {}
        self.provenance: dict[str, ProvenanceActivity] = {}
        self.proposals: dict[str, ProposedChange] = {}
        self._bundle = _bundle()

    def get_actor(self, record_id: str) -> Actor | None:
        return self.actors.get(record_id)

    def get_organization(self, record_id: str) -> Organization | None:
        return self.organizations.get(record_id)

    def get_evidence_target(self, record_id: str) -> EvidenceTarget | None:
        return self.evidence_targets.get(record_id)

    def get_document(self, record_id: str) -> Document | None:
        return Document(id=DOC_ID, source_id=SOURCE_ID, content_sha256="c" * 64)

    def get_document_representation_bundle(
        self, record_id: str
    ) -> DocumentRepresentationBundle | None:
        return self._bundle

    def list_identity_occurrences_for_evidence(
        self, evidence_target_id: str
    ) -> tuple[IdentityOccurrence, ...]:
        return tuple(
            r for r in self.occurrences.values() if r.evidence_target_id == evidence_target_id
        )

    def get_provenance_activity(self, record_id: str) -> ProvenanceActivity | None:
        return self.provenance.get(record_id)

    def save_actor(self, record: Actor) -> None:
        self.actors[record.id] = record

    def save_organization(self, record: Organization) -> None:
        self.organizations[record.id] = record

    def save_evidence_target(self, record: EvidenceTarget) -> None:
        self.evidence_targets[record.id] = record

    def save_identity_occurrence(self, record: IdentityOccurrence) -> None:
        self.occurrences[record.id] = record

    def save_provenance_activity(self, record: ProvenanceActivity) -> None:
        self.provenance[record.id] = record

    def save_proposed_change(self, record: ProposedChange) -> None:
        self.proposals[record.id] = record


def _proposal(
    *, decision: str = "new_identity", identity_name: str | None = "Mira"
) -> IdentityOccurrenceProposalInput:
    return IdentityOccurrenceProposalInput(
        identity_kind=IdentityOccurrenceKind.ACTOR,
        decision="new_identity" if decision == "new_identity" else "existing_identity",
        existing_identity_id=None if decision == "new_identity" else "act_existing",
        identity_name=identity_name,
        source_id=SOURCE_ID,
        document_id=DOC_ID,
        representation_id=REP_ID,
        text_view_id=TVW_ID,
        text_view_digest=hashlib.sha256(TEXT.encode()).hexdigest(),
        start_char=0,
        end_char=4,
        exact_text="Mira",
        node_id=NOD_ID,
    )


def test_nil_candidate_produces_a_typed_hold() -> None:
    candidate = GroundingCandidate(
        candidate_kind="nil", eligible=False, ambiguous=False, identity_name=None
    )
    with pytest.raises(IdentityOccurrenceHold) as error:
        propose_identity_occurrence(candidate, _proposal(), proposal_id="pcg_proposal", now=NOW)
    assert error.value.reason is IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE


def test_source_subject_review_cannot_propose_from_a_bare_range() -> None:
    bare_range = SourceRange(start=0, end=4, text="Mira")
    with pytest.raises(IdentityOccurrenceHold, match="bound review option"):
        propose_reviewed_identity_occurrence(
            cast(SourceSubjectReviewOption, bare_range),
            _proposal(),
            node_start_char=0,
            proposal_id="pcg_unverified",
            now=NOW,
        )


def test_acceptance_commits_new_identity_atomically() -> None:
    ledger = _Ledger()
    proposal = _mira_proposal("pcg_new_mira")
    assert proposal.review_status is ReviewStatus.PENDING
    assert proposal.proposed_json["basis"] == "grounding"

    occurrence = accept_identity_occurrence(proposal, ledger, agent="kotekomi_agent", now=NOW)

    assert occurrence.identity_kind is IdentityOccurrenceKind.ACTOR
    assert occurrence.identity_id in ledger.actors
    assert ledger.actors[occurrence.identity_id].name == "Mira"
    assert occurrence.evidence_target_id in ledger.evidence_targets
    assert occurrence.provenance_activity_id in ledger.provenance
    assert ledger.provenance[occurrence.provenance_activity_id].output_ids == (
        occurrence.identity_id,
        occurrence.evidence_target_id,
        occurrence.id,
    )
    assert ledger.occurrences[occurrence.id] == occurrence
    assert ledger.proposals["pcg_new_mira"].review_status is ReviewStatus.APPROVED


def test_acceptance_links_an_existing_identity() -> None:
    ledger = _Ledger()
    ledger.actors["act_existing"] = Actor(id="act_existing", name="Mira")
    candidate = GroundingCandidate(
        candidate_kind="knowledge_base_entity",
        eligible=True,
        ambiguous=False,
        identity_name="Mira",
    )
    proposal = propose_identity_occurrence(
        candidate,
        _proposal(decision="existing_identity", identity_name="Mira"),
        proposal_id="pcg_existing_mira",
        now=NOW,
    )

    occurrence = accept_identity_occurrence(proposal, ledger, agent="kotekomi_agent", now=NOW)

    assert occurrence.identity_id == "act_existing"
    assert tuple(ledger.actors) == ("act_existing",)
    assert occurrence.id in ledger.occurrences


def test_acceptance_rolls_back_on_unreplayable_evidence() -> None:
    ledger = _Ledger()
    candidate = GroundingCandidate(
        candidate_kind="knowledge_base_entity",
        eligible=True,
        ambiguous=False,
        identity_name="Mira",
    )
    malformed = IdentityOccurrenceProposalInput(
        identity_kind=IdentityOccurrenceKind.ACTOR,
        decision="new_identity",
        existing_identity_id=None,
        identity_name="Mira",
        source_id=SOURCE_ID,
        document_id=DOC_ID,
        representation_id=REP_ID,
        text_view_id=TVW_ID,
        text_view_digest=hashlib.sha256(TEXT.encode()).hexdigest(),
        start_char=0,
        end_char=5,
        exact_text="Mira",
        node_id=NOD_ID,
    )
    proposal = propose_identity_occurrence(
        candidate, malformed, proposal_id="pcg_bad_span", now=NOW
    )

    with pytest.raises(IdentityOccurrenceHold) as error:
        accept_identity_occurrence(proposal, ledger, agent="kotekomi_agent", now=NOW)

    assert error.value.reason is IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE
    assert ledger.evidence_targets == {}
    assert ledger.occurrences == {}
    assert ledger.actors == {}


def _mira_proposal(proposal_id: str) -> ProposedChange:
    candidate = GroundingCandidate(
        candidate_kind="knowledge_base_entity", eligible=True, ambiguous=False, identity_name="Mira"
    )
    return propose_identity_occurrence(candidate, _proposal(), proposal_id=proposal_id, now=NOW)


def test_reuse_keeps_original_acceptance_and_binds_the_later_proposal() -> None:
    ledger = _Ledger()
    first = accept_identity_occurrence(_mira_proposal("pcg_first"), ledger, agent="one", now=NOW)
    target = ledger.evidence_targets[first.evidence_target_id]
    original = ledger.provenance[first.provenance_activity_id]
    later = NOW + timedelta(days=1)
    second = accept_identity_occurrence(
        _mira_proposal("pcg_second"), ledger, agent="two", now=later
    )
    assert second == first
    assert ledger.evidence_targets == {target.id: target}
    assert ledger.provenance == {original.id: original}
    assert ledger.occurrences == {first.id: first}
    approved = ledger.proposals["pcg_second"]
    assert approved.accepted_json == first.model_dump(mode="json")
    assert approved.updated_at == later
    assert approved.provenance_activity_id == original.id


@pytest.mark.parametrize(
    ("damage", "reason"),
    [
        ("selector", IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE),
        ("missing_target", IdentityOccurrenceHoldReason.EVIDENCE_UNREPLAYABLE),
        ("missing_identity", IdentityOccurrenceHoldReason.INVALID_EXISTING_IDENTITY),
        ("missing_provenance", IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT),
        ("wrong_outputs", IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT),
        ("duplicate", IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT),
        ("kind", IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT),
        ("same_name_different_id", IdentityOccurrenceHoldReason.OCCURRENCE_CONFLICT),
    ],
)
def test_reuse_rejects_conflicting_or_damaged_bindings(
    damage: str, reason: IdentityOccurrenceHoldReason
) -> None:
    ledger = _Ledger()
    first = accept_identity_occurrence(_mira_proposal("pcg_first"), ledger, agent="one", now=NOW)
    proposal = _mira_proposal("pcg_second")
    if damage == "selector":
        target = ledger.evidence_targets[first.evidence_target_id]
        ledger.evidence_targets[target.id] = target.model_copy(update={"prefix_text": "changed"})
    elif damage == "missing_target":
        ledger.evidence_targets.clear()
    elif damage == "missing_identity":
        ledger.actors.clear()
    elif damage == "missing_provenance":
        ledger.provenance.clear()
    elif damage == "wrong_outputs":
        activity = ledger.provenance[first.provenance_activity_id]
        ledger.provenance[activity.id] = activity.model_copy(update={"output_ids": ("ioc_other",)})
    elif damage == "duplicate":
        ledger.occurrences["ioc_other"] = first.model_copy(update={"id": "ioc_other"})
    elif damage == "kind":
        proposal.proposed_json["identity_kind"] = "organization"
    elif damage == "same_name_different_id":
        ledger.actors["act_other"] = Actor(id="act_other", name="Mira")
        proposal.proposed_json.update(
            decision="existing_identity", existing_identity_id="act_other", identity_name=None
        )

    with pytest.raises(IdentityOccurrenceHold) as error:
        accept_identity_occurrence(proposal, ledger, agent="two", now=NOW + timedelta(days=1))
    assert error.value.reason is reason
    assert set(ledger.proposals) == {"pcg_first"}
    assert not ledger.organizations


def _ranking(*entries: tuple[str | None, float]) -> IngestedGroundingCandidate:
    return IngestedGroundingCandidate(
        start=0,
        end=4,
        exact_text="Mira",
        eligibility=EntityGroundingEligibilityStatus.ELIGIBLE,
        alternatives=tuple(
            EntityLinkCandidate(
                rank=rank,
                kind=EntityLinkCandidateKind.NIL
                if qid is None
                else EntityLinkCandidateKind.KNOWLEDGE_BASE_ENTITY,
                wikidata_id=qid,
                score=score,
                wikipedia_title="First title" if qid and rank == 1 else None,
            )
            for rank, (qid, score) in enumerate(entries, 1)
        ),
    )


@pytest.mark.parametrize(
    "entries",
    [
        (),
        ((None, 1.0),),
        ((None, 0.9), ("Q2", 0.1)),
        (("Q1", 0.5), ("Q2", 0.5)),
        (("Q1", 0.99), ("Q2", 0.01)),
    ],
)
def test_uncertain_ranks_hold_automatic_proposals_but_allow_local_review(
    entries: tuple[tuple[str | None, float], ...],
) -> None:
    mention = _ranking(*entries)
    assert [(row.wikidata_id, row.score) for row in mention.alternatives] == list(entries)
    assert mention.candidate.identity_name is None
    with pytest.raises(IdentityOccurrenceHold) as error:
        propose_identity_occurrence(mention.candidate, _proposal(), proposal_id="pcg_auto", now=NOW)
    assert error.value.reason is IdentityOccurrenceHoldReason.CANDIDATE_NOT_ACCEPTABLE

    ledger = _Ledger()
    ledger.actors["act_existing"] = Actor(id="act_existing", name="Mira")
    proposal = propose_reviewed_identity_occurrence(
        mention,
        _proposal(decision="existing_identity", identity_name=None),
        node_start_char=0,
        proposal_id="pcg_reviewed",
        now=NOW,
    )
    assert proposal.proposed_json["basis"] == "operator"
    accepted = accept_identity_occurrence(proposal, ledger, agent="reviewer", now=NOW)
    assert accepted.identity_id == "act_existing"
    assert len(ledger.actors) == 1


def test_weak_single_suggestion_keeps_its_title_and_requires_a_bound_local_decision() -> None:
    mention = _ranking(("Q1", 0.01))
    assert mention.alternatives[0].wikipedia_title == "First title"
    assert mention.candidate.identity_name is None
    with pytest.raises(IdentityOccurrenceHold, match="eligible source occurrence"):
        propose_reviewed_identity_occurrence(
            mention, _proposal(), node_start_char=10, proposal_id="pcg_wrong_node", now=NOW
        )
    with pytest.raises(ValueError, match="Class evidence"):
        IngestedGroundingCandidate(
            start=0,
            end=4,
            exact_text="Mira",
            eligibility=mention.eligibility,
            alternatives=mention.alternatives,
            linked_entity_classes=LinkedEntityClassEvidence(wikidata_id="Q2", classes=()),
        )
