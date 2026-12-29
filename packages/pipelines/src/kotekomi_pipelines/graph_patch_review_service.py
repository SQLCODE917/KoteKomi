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

from kotekomi_pipelines.config import PipelineConfig
from kotekomi_pipelines.event_review_workflow import validate_event_proposal_acceptance


def create_review_patch_command_service(config: PipelineConfig) -> ReviewPatchCommandService:
    if not config.ledger_path.is_file():
        raise ReviewPatchCommandError("storage_unavailable", "Review requires an existing Ledger.")

    @contextmanager
    def session(write: bool) -> Generator[ReviewPatchCommandSession]:
        try:
            with (
                sqlite_ledger_transaction(
                    config.ledger_path, create=False, immediate=write
                ) as repository,
                repository.reuse_verified_document_representation_bundles(),
            ):
                yield ReviewPatchCommandSession(
                    repository,
                    validate_event_proposal_acceptance(
                        config.ledger_path, config.archive_path, repository
                    ),
                )
        except sqlite3.Error as error:
            raise ReviewPatchCommandError("storage_unavailable", str(error)) from error

    return ReviewPatchCommandService(session, LocalArchiveStore(config.archive_path))
