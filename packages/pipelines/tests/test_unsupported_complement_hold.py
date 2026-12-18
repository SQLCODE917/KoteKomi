"""A source-bound unsupported complement stays held through review and replay."""

from pathlib import Path

from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    EventCompositionStatus,
    EventConstructionDecisionInput,
    IngestionTokenArtifact,
)
from kotekomi_domain import AssertionType, AttributionBasis, IdentityOccurrenceKind, SourceAuthority
from kotekomi_pipelines.event_review_workflow import record_review_decision

from packages.application.tests.test_announcement_completion import EVENT
from packages.pipelines.tests.test_announcement_review import FIXTURE
from packages.pipelines.tests.test_ipi_production_promotion import (
    RUN,
    _seed_capture,  # pyright: ignore[reportPrivateUsage]
)
from packages.pipelines.tests.test_operator_journey import NOW, Journey


def test_unsupported_complement_holds_through_the_pipeline(tmp_path: Path) -> None:
    journey = Journey(tmp_path)
    _seed_capture(journey, overlay=FIXTURE)
    journey.run_id = RUN
    journey.event_id = EVENT

    (captured_artifact,) = (FIXTURE / "token-artifacts").glob("*.json")
    path = journey.state / "token-artifacts" / captured_artifact.name
    artifact = IngestionTokenArtifact.model_validate_json(path.read_bytes())
    platform = next(t for t in artifact.tokens if t.text == "platform")
    assert platform.dependency_relation == "appos"
    # A second appositive on GenAI.mil makes the completion ambiguous.
    tokens = tuple(
        token.model_copy(
            update={"head_token_id": platform.head_token_id, "dependency_relation": "appos"}
        )
        if token.text == "Department" and token.head_token_id == platform.token_id
        else token
        for token in artifact.tokens
    )
    path.write_text(artifact.model_copy(update={"tokens": tokens}).model_dump_json())

    packet = journey.packet()
    assert packet.hold_reason == "unsupported_object_complement"
    assert packet.object_completion is None
    assert packet.object_text == "GenAI.mil"
    assert packet.time_qualifier_text == "In  December  2025"
    candidate = next(c for c in packet.candidates if c.exact_text == "Pete  Hegseth")

    review = record_review_decision(
        ledger_path=journey.ledger,
        archive_path=journey.archive,
        ingestion_run_id=RUN,
        event_id=EVENT,
        now=NOW,
        decision=EventConstructionDecisionInput(
            candidate_start=candidate.start,
            candidate_end=candidate.end,
            exact_text=candidate.exact_text,
            identity_kind=IdentityOccurrenceKind.ACTOR,
            identity_decision="new_identity",
            existing_identity_id=None,
            identity_name="Pete Hegseth",
            predicate="announced",
            assertion_type=AssertionType.REPORTED_OBSERVATION,
            source_authority=SourceAuthority.SECONDARY,
            attribution_basis=AttributionBasis.DIRECT_DOCUMENT,
            reviewer="operator",
        ),
    )
    assert review.identity_occurrence_id is not None
    store = CompositionOutcomeStore(journey.state / "composition-outcomes")
    for _ in range(2):
        result = journey.recompose()
        assert result.status is EventCompositionStatus.HELD
        assert result.hold_reason == "unsupported_object_complement"
        assert result.assertion is None
        assert result.object_text is None
        assert store.load(EVENT) == result
        (annotation,) = store.annotations((EVENT,))
        assert annotation.status == "held"
        assert annotation.hold_reason == "unsupported_object_complement"

        with sqlite_ledger_transaction(journey.ledger) as ledger:
            occurrence = ledger.get_identity_occurrence(review.identity_occurrence_id)
            assert (
                occurrence is not None
                and occurrence.evidence_target_id == review.evidence_target_id
            )
            assert ledger.get_event_construction_review_for_event(EVENT) == review
            assert ledger.list_assertions() == ()
            assert not any(
                change.proposed_json.get("record_type") == "Assertion"
                for change in ledger.list_proposed_changes()
            )
