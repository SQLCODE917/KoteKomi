"""Local SQLite review command session shared by CLI and loopback transports."""

import sqlite3
from collections.abc import Generator
from contextlib import contextmanager

from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_application.graph_patch_review_commands import (
    ReviewPatchCommandError,
    ReviewPatchCommandService,
    ReviewPatchCommandSession,
)
from kotekomi_application.graph_patch_review_held import VerifiedHeldEventSource
from kotekomi_application.graph_patch_review_plan import ReviewPatchPlanInput
from kotekomi_application.held_event_construction import HeldEventConstruction

from kotekomi_pipelines.config import PipelineConfig
from kotekomi_pipelines.event_review_workflow import (
    read_held_event_choices,
    read_held_event_choices_batch,
    stage_held_event_construction,
    validate_event_proposal_acceptance,
)


def create_review_patch_command_service(config: PipelineConfig) -> ReviewPatchCommandService:
    if not config.ledger_path.is_file():
        raise ReviewPatchCommandError("storage_unavailable", "Review requires an existing Ledger.")

    @contextmanager
    def session(write: bool) -> Generator[ReviewPatchCommandSession]:
        try:
            with (
                sqlite_ledger_transaction(
                    config.ledger_path, create=False, immediate=write, rollback_only=not write
                ) as repository,
                repository.reuse_verified_document_representation_bundles(),
            ):

                def stage(
                    request: ReviewPatchPlanInput, source: VerifiedHeldEventSource
                ) -> HeldEventConstruction:
                    choice = request.held_choice
                    if choice is None:
                        raise ValueError("An explicit held source choice is required.")
                    return stage_held_event_construction(
                        ledger_path=config.ledger_path,
                        archive_path=config.archive_path,
                        ingestion_run_id=request.ingestion_run_id,
                        event_id=source.event_id,
                        decision=choice.decision,
                        expected_packet_sha256=choice.packet_sha256,
                        repository=repository,
                        now=request.reviewed_at,
                        verified_source=source,
                        pending_subject_proposal_id=choice.pending_subject_proposal_id,
                    )

                yield ReviewPatchCommandSession(
                    repository,
                    validate_event_proposal_acceptance(
                        config.ledger_path, config.archive_path, repository
                    ),
                    held_stage=stage,
                    held_preview=repository.preview_event_construction,
                    held_choices=lambda source: read_held_event_choices(
                        ledger_path=config.ledger_path,
                        archive_path=config.archive_path,
                        ingestion_run_id=source.source.run.id,
                        event_id=source.event_id,
                        repository=repository,
                        verified_source=source,
                    ),
                    held_choices_batch=lambda sources: read_held_event_choices_batch(
                        ledger_path=config.ledger_path,
                        archive_path=config.archive_path,
                        repository=repository,
                        sources=sources,
                    ),
                )
        except sqlite3.Error as error:
            raise ReviewPatchCommandError("storage_unavailable", str(error)) from error

    return ReviewPatchCommandService(session, LocalArchiveStore(config.archive_path))
