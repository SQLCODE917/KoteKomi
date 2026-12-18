from datetime import UTC, datetime, timedelta

import pytest
from kotekomi_application.ingestion_change_sets import (
    build_ingestion_change_set_record,
    validate_ingestion_change_set_digest,
)
from kotekomi_domain import IngestionChangeSetOrigin


def test_change_set_identity_keeps_its_canonical_content() -> None:
    closed_at = datetime(2026, 11, 27, tzinfo=UTC)
    change_set = build_ingestion_change_set_record(
        ingestion_run_id="igr_older",
        analysis_run_id="arn_older",
        representation_id="rep_example",
        coverage_report_digest="c" * 64,
        proposed_change_ids=("pcg_alpha", "pcg_beta"),
        analysis_origin=IngestionChangeSetOrigin.REUSED,
        closed_at=closed_at,
    )

    expected_digest = "a74df9508b467976c6d977108d4cf08454d8a2e5fe78a31029b75647e5747d92"
    assert change_set.id == f"ics_{expected_digest[:24]}"
    assert change_set.change_set_digest == expected_digest
    restored = type(change_set).model_validate_json(change_set.model_dump_json())
    validate_ingestion_change_set_digest(restored)
    validate_ingestion_change_set_digest(
        restored.model_copy(update={"closed_at": closed_at + timedelta(hours=1)})
    )

    for update in ({"analysis_origin": IngestionChangeSetOrigin.EXECUTED}, {"id": "ics_wrong"}):
        with pytest.raises(ValueError, match="IngestionChangeSet digest is invalid"):
            validate_ingestion_change_set_digest(restored.model_copy(update=update))
