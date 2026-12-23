"""Live ingestion and stored replay drivers for the layered extraction viewer.

The presenter validates phase results and emits UI-neutral paragraph snapshots.
Textual owns interactive screen updates; plain output uses the same annotations.
The representation bundle is loaded lazily and cached for the operation.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sqlite3
import sys
import tempfile
import time
from collections.abc import Callable, Sequence
from dataclasses import replace
from functools import partial
from io import StringIO
from pathlib import Path
from threading import Event
from typing import TextIO

from kotekomi_adapters import LocalArchiveStore
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_adapters.extraction_view.execution import IngestionProcess
from kotekomi_adapters.extraction_view.render import render_live_block
from kotekomi_adapters.extraction_view.source import (
    InspectionArtifactLoader,
    InspectionSourceLoader,
)
from kotekomi_adapters.extraction_view.tui import ReplayApp, SavedParagraphView
from kotekomi_adapters.sqlite_ledger import sqlite_ledger_transaction
from kotekomi_application.composition_inspection import (
    CompositionSourceMismatchError,
    enrich_composition_annotation,
)
from kotekomi_application.ingestion_debug_summary import DebugSummary, resolve_copied_witness
from kotekomi_application.ingestion_execution import (
    StoppedExecutionInput,
    StoppedExecutionResult,
    finalize_inspection_execution,
)
from kotekomi_application.ingestion_inspection import (
    CompositionAnnotation,
    InspectionContext,
    InspectionRecord,
    ParagraphInput,
    ParagraphSnapshot,
)
from kotekomi_application.ingestion_runs import UtcIngestionRunClock
from kotekomi_application.inspection_session import InspectionSession
from kotekomi_domain import IngestionRun

from kotekomi_pipelines.config import PipelineConfig, load_config
from kotekomi_pipelines.event_review_workflow import paragraph_event_review_readiness
from kotekomi_pipelines.ingestion_run_inputs import (
    inspection_archive_root,
    load_selected_ingestion_paragraphs,
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow
from kotekomi_pipelines.replay_reader.ingestion_worker import run_ingestion_worker
from kotekomi_pipelines.replay_reader.transport import (
    load_paragraph_inputs,
    resolve_replay_storage,
)


def _is_interactive(stream: TextIO) -> bool:
    return stream.isatty() and os.environ.get("TERM") != "dumb"


def _write_plain_snapshot(snapshot: ParagraphSnapshot, stream: TextIO) -> None:
    stream.write(f"paragraph {snapshot.ordinal + 1}/{snapshot.total} · {snapshot.status}\n")
    stream.write(render_live_block(snapshot.profile, snapshot.profile.present_stages) + "\n")
    if snapshot.error:
        stream.write(snapshot.error + "\n")


def create_inspection_session(
    ledger_path: Path,
    *,
    archive_path: Path | None = None,
    stream: TextIO | None = None,
    on_snapshot: Callable[[ParagraphSnapshot], None] | None = None,
    select_ordinal: int | None = None,
    context: InspectionContext | None = None,
    show_composition: bool = True,
) -> InspectionSession:
    def publish(snapshot: ParagraphSnapshot) -> None:
        if on_snapshot is not None:
            on_snapshot(snapshot)
        if stream is not None:
            _write_plain_snapshot(snapshot, stream)

    archive = LocalArchiveStore(archive_path or ledger_path.parent / "archive")
    if context is not None:
        context = replace(
            context, archive_root=inspection_archive_root(ledger_path, archive.archive_root)
        )
    composition_store = CompositionOutcomeStore(ledger_path.parent / "composition-outcomes")

    def composition_source(event_ids: tuple[str, ...]) -> tuple[CompositionAnnotation, ...]:
        annotations = composition_store.annotations(event_ids)
        assertion_ids = tuple(
            item.assertion.id for item in annotations if item.assertion is not None
        )
        if not assertion_ids:
            return annotations
        with sqlite_ledger_transaction(ledger_path, create=False) as repository:
            proposals = repository.list_proposed_changes_for_stable_labels(assertion_ids)
            enriched: list[CompositionAnnotation] = []
            for item in annotations:
                subject = None
                evidence = None
                if item.assertion is not None and len(item.assertion.evidence_target_ids) == 1:
                    evidence = repository.get_evidence_target(item.assertion.evidence_target_ids[0])
                    if evidence is not None and evidence.source_id not in item.assertion.source_ids:
                        evidence = None
                identity = None if item.assertion is None else item.assertion.subject_entity_id
                if identity is not None:
                    if identity.startswith("act_"):
                        subject = repository.get_actor(identity)
                    elif identity.startswith("org_"):
                        subject = repository.get_organization(identity)
                    else:
                        raise ValueError("Unsupported subject kind in composed inspection.")
                enriched.append(
                    enrich_composition_annotation(
                        item,
                        subject=subject,
                        proposals=proposals,
                        document_id=None if evidence is None else evidence.document_id,
                    )
                )
            return tuple(enriched)

    return InspectionSession(
        InspectionSourceLoader(ledger_path),
        on_snapshot=publish,
        select_ordinal=select_ordinal,
        context=context,
        artifacts_port=InspectionArtifactLoader(archive),
        composition_source=composition_source if show_composition else None,
        review_source=partial(paragraph_event_review_readiness, ledger_path)
        if show_composition
        else None,
    )


class LiveIngestionInspection:
    """Build the live presenter from the configuration and Run used for extraction."""

    def __init__(
        self,
        *,
        on_snapshot: Callable[[ParagraphSnapshot], None],
        select_ordinal: int | None,
        stderr: TextIO,
    ) -> None:
        self._on_snapshot = on_snapshot
        self._select_ordinal = select_ordinal
        self._stderr = stderr
        self._session: InspectionSession | None = None

    def prepare(self, config: PipelineConfig, run: IngestionRun) -> InspectionSession:
        self._session = create_inspection_session(
            config.ledger_path,
            archive_path=config.archive_path,
            on_snapshot=self._publish,
            select_ordinal=self._select_ordinal,
            context=InspectionContext(run.id, str(config.ledger_path.parent)),
        )
        return self._session

    def _publish(self, snapshot: ParagraphSnapshot) -> None:
        # The session has already loaded the evidence. This boundary only delivers the view.
        try:
            self._on_snapshot(snapshot)
        except Exception as error:
            self._stderr.write(f"Presentation error: {error}\n")

    def refresh_composition(self) -> None:
        if self._session is not None:
            self._session.refresh_composition()


def finalize_stopped_ingestion(
    ledger_path: Path, record_id: str, interrupted: bool
) -> StoppedExecutionResult:
    """Close an admitted run without creating storage after a pre-admission stop."""
    try:
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            return finalize_inspection_execution(
                StoppedExecutionInput(record_id, interrupted), ledger, UtcIngestionRunClock()
            )
    except sqlite3.OperationalError as error:
        if error.sqlite_errorcode == sqlite3.SQLITE_CANTOPEN and not ledger_path.exists():
            return StoppedExecutionResult("not_started", None)
        # A worker stopped during initialization may have created the file without the Run table.
        if error.sqlite_errorcode == sqlite3.SQLITE_ERROR and str(error) == (
            "no such table: ingestion_runs"
        ):
            return StoppedExecutionResult("not_started", None)
        raise


def _project_saved_paragraphs(
    ledger_path: Path,
    archive_path: Path,
    paragraphs: Sequence[ParagraphInput],
    *,
    running_document_total: int | None = None,
) -> tuple[ParagraphSnapshot, ...]:
    snapshots: list[ParagraphSnapshot] = []
    presenter = create_inspection_session(
        ledger_path,
        archive_path=archive_path,
        on_snapshot=snapshots.append,
        show_composition=running_document_total is None,
    )
    presenter.replay_stored(
        paragraphs, None, document_total=running_document_total, emit_progress=False
    )
    return tuple(snapshots)


def _refresh_bound_paragraph(
    ledger_path: Path, archive_path: Path, opened: ParagraphInput
) -> tuple[tuple[ParagraphSnapshot, ...], bool]:
    context = opened.context
    if context is None or context.receipt_id is None:
        raise ValueError("The opened paragraph has no Run-bound receipt.")
    paragraphs, running_document_total = load_selected_ingestion_paragraphs(
        ledger_path,
        archive_path,
        ingestion_run_id=context.ingestion_run_id,
        ordinal=opened.ordinal,
        paragraph_node_id=opened.paragraph_node_id,
        refresh=True,
    )

    paragraph = next((p for p in paragraphs if p.ordinal == opened.ordinal), None)
    if (
        paragraph is None
        or paragraph.context is None
        or replace(paragraph, context=replace(paragraph.context, coverage_report_id=None)) != opened
    ):
        raise ValueError("The opened paragraph no longer matches this Run's saved evidence.")

    snapshots = _project_saved_paragraphs(
        ledger_path,
        archive_path,
        paragraphs,
        running_document_total=running_document_total,
    )
    opened_snapshot = next(snapshot for snapshot in snapshots if snapshot.ordinal == opened.ordinal)
    if opened_snapshot.error is not None:
        raise ValueError(opened_snapshot.error)
    return snapshots, running_document_total is not None


def replay_paragraphs(
    paragraphs: Sequence[ParagraphInput],
    select_ordinal: int | None,
    *,
    plain: bool,
    delay: float,
    ledger_path: Path,
    archive_path: Path | None = None,
    initial_witness: InspectionRecord | None = None,
    saved_view: SavedParagraphView | None = None,
    running_document_total: int | None = None,
) -> int:
    stop = Event()

    def operation(
        on_snapshot: Callable[[ParagraphSnapshot], None],
        out: TextIO | None = None,
        *,
        wait_for_phase: Callable[[], None] | None = None,
    ) -> int:
        if saved_view is not None:
            if out is not None:
                selected = next(
                    snapshot
                    for snapshot in saved_view.snapshots
                    if snapshot.ordinal == saved_view.selected_ordinal
                )
                _write_plain_snapshot(selected, out)
            return int(any(snapshot.error is not None for snapshot in saved_view.snapshots))
        presenter = create_inspection_session(
            ledger_path,
            archive_path=archive_path,
            stream=out,
            on_snapshot=on_snapshot,
            show_composition=running_document_total is None,
        )
        presenter.replay_stored(
            paragraphs,
            select_ordinal,
            delay,
            stop,
            document_total=running_document_total,
            wait_for_phase=wait_for_phase,
        )
        return 130 if stop.is_set() else (1 if presenter.presentation_failed else 0)

    if plain or not _is_interactive(sys.stdout):
        output = StringIO()
        pause_offsets: list[int] = []
        try:
            if running_document_total is not None:
                output.write("Saved paragraph only (Ledger recorded the Run as running)\n")
            if initial_witness is not None:
                span = initial_witness.spans[0]
                output.write(
                    f"Witness {initial_witness.record_id} · {span.start}:{span.end} "
                    f"{json.dumps(span.text, ensure_ascii=False)}\n"
                )
            code = operation(
                lambda snapshot: None,
                output,
                wait_for_phase=lambda: pause_offsets.append(output.tell()),
            )
        except CompositionSourceMismatchError as error:
            sys.stderr.write(f"Presentation error: {error}\n")
            return 1
        rendered = output.getvalue()
        start = 0
        for offset in pause_offsets:
            sys.stdout.write(rendered[start:offset])
            sys.stdout.flush()
            time.sleep(delay)
            start = offset
        sys.stdout.write(rendered[start:])
        return code
    app = ReplayApp(
        lambda on_snapshot, out, err: operation(on_snapshot),
        mode="replay",
        cancel=stop.set,
        initial_witness=initial_witness,
        saved_view=saved_view,
        running_checkpoint=running_document_total is not None,
        refresh_checkpoint=(
            partial(
                _refresh_bound_paragraph,
                ledger_path,
                archive_path or ledger_path.parent / "archive",
                paragraphs[0],
            )
            if running_document_total is not None
            else None
        ),
    )
    result = app.run()
    return app.operation_code if result is None else result


def _isolated_config(config: PipelineConfig, ledger: Path, archive: Path) -> str:
    runtime = config.model_execution
    lines = [
        f"ledger_path = {_toml(ledger)}",
        f"archive_path = {_toml(archive)}",
        'runtime_profile = "hp8-canonical"',
        "",
        "[processing]",
        'representation_policy_version = "deposited-source-v1"',
        "",
        "[runtime_profiles.hp8-canonical]",
        f"adapter = {_toml(runtime.adapter)}",
        f"endpoint = {_toml(runtime.endpoint)}",
        f"model = {_toml(runtime.model)}",
        f"timeout_seconds = {runtime.timeout_seconds}",
        f"context_tokens = {runtime.context_tokens}",
        f"max_output_tokens = {runtime.max_output_tokens}",
        "",
        "[model_resources]",
        f"root = {_toml(config.model_resource_root)}",
    ]
    linker = config.entity_linking
    lines.extend(
        (
            "",
            "[entity_linking]",
            f"adapter = {_toml(linker.adapter)}",
            f"timeout_seconds = {linker.timeout_seconds}",
        )
    )
    return "\n".join(lines) + "\n"


def _toml(value: object) -> str:
    return json.dumps(str(value), ensure_ascii=False)


def _replay_existing(state_root: Path, args: argparse.Namespace) -> int:
    select_ordinal = None if args.paragraph is None else args.paragraph - 1
    witness = None
    saved_view = None
    running_document_total = None
    try:
        storage = resolve_replay_storage(state_root, args.config)
        run_id = args.ingestion_run
        summary = None
        if args.witness_summary is not None:
            summary = DebugSummary.model_validate_json(args.witness_summary.read_bytes())
            if summary.context is None:
                raise ValueError("The copied summary has no IngestionRun.")
            if run_id is not None and run_id != summary.context.ingestion_run_id:
                raise ValueError("The copied witness belongs to a different IngestionRun.")
            run_id = summary.context.ingestion_run_id
        if run_id is not None and (select_ordinal is not None or summary is not None):
            paragraphs, running_document_total = load_selected_ingestion_paragraphs(
                storage.ledger_path,
                storage.archive_path,
                ingestion_run_id=run_id,
                ordinal=select_ordinal,
                paragraph_node_id=None if summary is None else summary.source.paragraph_node_id,
            )
        else:
            paragraphs = load_paragraph_inputs(
                storage.ledger_path, storage.archive_path, ingestion_run_id=run_id
            )
        active_checkpoint = running_document_total is not None and args.delay == 0
        settled_witness = (
            running_document_total is None
            and summary is not None
            and not args.plain
            and _is_interactive(sys.stdout)
        )
        snapshots = (
            _project_saved_paragraphs(
                storage.ledger_path,
                storage.archive_path,
                paragraphs,
                running_document_total=running_document_total,
            )
            if active_checkpoint or settled_witness
            else ()
        )
        if summary is not None:
            ordinal, witness = resolve_copied_witness(
                summary,
                paragraphs,
                projections={snapshot.ordinal: snapshot for snapshot in snapshots},
            )
            if select_ordinal is not None and select_ordinal != ordinal:
                raise ValueError("The copied witness belongs to a different paragraph.")
            select_ordinal = ordinal
        if snapshots:
            assert select_ordinal is not None
            saved_view = SavedParagraphView(snapshots, select_ordinal)
    except (OSError, ValueError, sqlite3.Error) as error:
        raise SystemExit(f"cannot replay existing state root {state_root}: {error}") from error

    if select_ordinal is not None and not any(
        paragraph.ordinal == select_ordinal for paragraph in paragraphs
    ):
        raise SystemExit(f"no paragraph with ordinal {select_ordinal}")

    return replay_paragraphs(
        paragraphs,
        select_ordinal,
        plain=args.plain,
        delay=args.delay,
        ledger_path=storage.ledger_path,
        archive_path=storage.archive_path,
        initial_witness=witness,
        saved_view=saved_view,
        running_document_total=running_document_total,
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="kotekomi-live-replay",
        description=(
            "Run canonical HP-8 ingestion once and replay stage annotations live, "
            "or replay previously persisted annotations when --state-root already "
            "holds a completed run."
        ),
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="pipeline config for ingestion or the Ledger and Archive in a saved state root",
    )
    parser.add_argument(
        "--source",
        type=Path,
        default=None,
        help="source file for ingestion; required unless replaying existing state",
    )
    parser.add_argument(
        "--url",
        default=None,
        help="source URL for ingestion; required unless replaying existing state",
    )
    parser.add_argument(
        "--state-root",
        type=Path,
        default=None,
        help=(
            "isolated Ledger directory; an existing kotekomi.db is replayed using "
            "its configured Archive or the default archive/"
        ),
    )
    parser.add_argument(
        "--ingestion-run",
        default=None,
        help="stored IngestionRun ID to replay; defaults to the latest run in Ledger history",
    )
    parser.add_argument(
        "--witness-summary",
        type=Path,
        help="reopen the selected stage witness from a copied paragraph summary JSON file",
    )
    parser.add_argument(
        "--paragraph",
        type=int,
        default=None,
        help="one-based paragraph ordinal to replay; omit to replay all paragraphs",
    )
    parser.add_argument(
        "--delay",
        type=float,
        default=0.0,
        help="seconds between stored phase results; fresh ingestion updates immediately",
    )
    parser.add_argument(
        "--plain",
        action="store_true",
        help="use ANSI-free source-attached output instead of Textual",
    )
    args = parser.parse_args(argv)

    if not math.isfinite(args.delay) or args.delay < 0:
        parser.error("--delay must be finite and >= 0")
    if args.paragraph is not None and args.paragraph < 1:
        parser.error("--paragraph must be >= 1")

    if args.state_root is not None:
        state_root = args.state_root.resolve()
        if state_root.exists():
            return _replay_existing(state_root, args)
    else:
        state_root = None

    if args.ingestion_run is not None:
        parser.error("--ingestion-run requires an existing --state-root")
    if args.witness_summary is not None:
        parser.error("--witness-summary requires an existing --state-root")

    if args.config is None or args.source is None or args.url is None:
        parser.error("--config, --source, and --url are required to run ingestion")

    source = args.source.resolve()
    configured = load_config(
        config_path=args.config,
        ledger_path_override=None,
        archive_path_override=None,
    )

    temporary: tempfile.TemporaryDirectory[str] | None = None
    if state_root is None:
        temporary = tempfile.TemporaryDirectory(prefix="kotekomi-live-replay-")
        root = Path(temporary.name)
    else:
        root = state_root
        root.mkdir(parents=True)

    try:
        ledger_path = (root / "kotekomi.db").resolve()
        archive_path = root / "archive"
        config_path = root / "kotekomi.toml"
        config_path.write_text(
            _isolated_config(configured, ledger_path, archive_path),
            encoding="utf-8",
        )
        select_ordinal = None if args.paragraph is None else args.paragraph - 1
        if args.plain or not _is_interactive(sys.stdout):
            out, err = sys.stdout, sys.stderr
            inspection = LiveIngestionInspection(
                on_snapshot=lambda snapshot: _write_plain_snapshot(snapshot, out),
                select_ordinal=select_ordinal,
                stderr=err,
            )
            return run_ingestion_workflow(
                config_path=config_path,
                source_file_path=source,
                source_url=args.url,
                stdout=out,
                stderr=err,
                inspection_ledger_path=ledger_path,
                prepare_inspection=inspection.prepare,
                on_composed=lambda _records: inspection.refresh_composition(),
            ).ingestion_code

        def stopped(record_id: str, interrupted: bool) -> None:
            finalize_stopped_ingestion(ledger_path, record_id, interrupted)

        process = IngestionProcess(
            config_path=str(config_path),
            source_path=str(source),
            source_url=args.url,
            ledger_path=str(ledger_path),
            paragraph_ordinal=select_ordinal,
            worker=run_ingestion_worker,
            on_stopped=stopped,
        )
        app = ReplayApp(process.run, mode="ingestion", cancel=process.cancel)
        result = app.run()
        return app.operation_code if result is None else result
    finally:
        if temporary is not None:
            temporary.cleanup()


if __name__ == "__main__":
    raise SystemExit(main())
