"""Assertions for attempt-distinct but semantically identical PDF accounting."""

from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository
from kotekomi_domain import OutputDisposition, PdfPageAccountingBundle, ProcessingAttemptStatus


def assert_equivalent_pdf_page_accounting(
    first: PdfPageAccountingBundle,
    second: PdfPageAccountingBundle,
) -> None:
    """Ignore orchestration identities while comparing authoritative page facts."""

    assert first.preflight_report.model_dump(
        exclude={
            "id",
            "processing_attempt_id",
            "page_inventory_ids",
            "page_extraction_status_ids",
            "transformation_artifact_ids",
        }
    ) == second.preflight_report.model_dump(
        exclude={
            "id",
            "processing_attempt_id",
            "page_inventory_ids",
            "page_extraction_status_ids",
            "transformation_artifact_ids",
        }
    )
    assert tuple(
        page.model_dump(exclude={"id", "preflight_report_id"}) for page in first.page_inventory
    ) == tuple(
        page.model_dump(exclude={"id", "preflight_report_id"}) for page in second.page_inventory
    )
    assert tuple(
        status.model_dump(
            exclude={
                "id",
                "preflight_report_id",
                "page_inventory_id",
                "transformation_artifact_ids",
            }
        )
        for status in first.page_extraction_statuses
    ) == tuple(
        status.model_dump(
            exclude={
                "id",
                "preflight_report_id",
                "page_inventory_id",
                "transformation_artifact_ids",
            }
        )
        for status in second.page_extraction_statuses
    )
    assert tuple(
        artifact.model_dump(exclude={"id", "preflight_report_id"})
        for artifact in first.transformation_artifacts
    ) == tuple(
        artifact.model_dump(exclude={"id", "preflight_report_id"})
        for artifact in second.transformation_artifacts
    )
    assert first.transformation_blobs == second.transformation_blobs


def assert_retained_pdf_accounting(
    first: PdfPageAccountingBundle,
    second: PdfPageAccountingBundle,
    ledger: SQLiteLedgerRepository,
) -> None:
    """A successful ordinary retry reuses the original immutable report and artifacts."""
    assert second == first
    report = first.preflight_report
    attempts = ledger.list_processing_attempts(report.processing_task_fingerprint_id)
    assert len(attempts) == 2
    outcomes = tuple(ledger.get_processing_attempt_outcome(attempt.id) for attempt in attempts)
    assert all(outcome is not None for outcome in outcomes)
    original = ledger.get_processing_attempt_outcome(report.processing_attempt_id)
    assert original is not None
    assert original.status is ProcessingAttemptStatus.SUCCEEDED
    assert original.output_disposition is OutputDisposition.CREATED
    (retry,) = tuple(outcome for outcome in outcomes if outcome != original)
    assert retry is not None
    assert retry.status is ProcessingAttemptStatus.SUCCEEDED
    assert retry.output_disposition is OutputDisposition.REUSED
    assert retry.reused_from_attempt_id == original.attempt_id
    assert retry.output_artifacts == original.output_artifacts
    assert retry.provenance_activity_id is None
