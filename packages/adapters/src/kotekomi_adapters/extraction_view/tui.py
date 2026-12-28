"""Textual application for live and stored source-attached extraction intelligence."""

from __future__ import annotations

import asyncio
import os
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from io import StringIO

from kotekomi_application.composition_inspection import COMPOSITION_LAYER, INSPECTION_LAYERS
from kotekomi_application.ingestion_debug_summary import (
    OperationMode,
    OperationStatus,
    SnapshotOperation,
    build_debug_summary,
    phase_statuses,
)
from kotekomi_application.ingestion_execution import (
    CompositionFailure,
    FinishedEvent,
)
from kotekomi_application.ingestion_inspection import (
    InspectionClipboardPort,
    InspectionControlPort,
    InspectionRecord,
    ParagraphSnapshot,
)
from rich.style import Style
from rich.text import Text
from textual import events, work
from textual.app import App, ComposeResult
from textual.binding import Binding
from textual.containers import Horizontal, VerticalScroll
from textual.message import Message
from textual.widgets import Footer, RichLog, Static

from kotekomi_adapters.extraction_view.clipboard import ClipboardAdapter
from kotekomi_adapters.extraction_view.render import (
    STAGE_COLORS,
    STAGE_LABELS,
    AnnotatedRow,
    annotated_rows,
    profile_annotations,
)


class ParagraphChanged(Message):
    def __init__(self, snapshot: ParagraphSnapshot) -> None:
        super().__init__()
        self.snapshot = snapshot


class StatusChanged(Message):
    def __init__(self, text: str, is_error: bool = False) -> None:
        super().__init__()
        self.text = text
        self.is_error = is_error


class OperationFinished(Message):
    def __init__(self, result: FinishedEvent | int) -> None:
        super().__init__()
        if isinstance(result, FinishedEvent):
            self.code, self.finished = result.code, result
        else:
            self.code, self.finished = result, None


class MessageStream(StringIO):
    """A worker-owned output stream; posts lines without replacing global stdout."""

    def __init__(self, post: Callable[[Message], bool], *, is_error: bool = False) -> None:
        super().__init__()
        self._post = post
        self._is_error = is_error
        self._pending = ""

    def write(self, text: str) -> int:
        self._pending += text
        if self._is_error:
            complete, newline, pending = self._pending.rpartition("\n")
            if newline:
                self._pending = pending
                if complete:
                    self._post(StatusChanged(complete, True))
            return len(text)
        while "\n" in self._pending:
            line, self._pending = self._pending.split("\n", 1)
            if line:
                self._post(StatusChanged(line, self._is_error))
        return len(text)

    def flush(self) -> None:
        if self._pending:
            self._post(StatusChanged(self._pending, self._is_error))
            self._pending = ""


class SourcePane(Static):
    can_focus = True

    class AnnotationSelected(Message):
        def __init__(self, key: str, paragraph_node_id: str) -> None:
            super().__init__()
            self.key = key
            self.paragraph_node_id = paragraph_node_id

    def on_click(self, event: events.Click) -> None:
        key = event.style.meta.get("annotation")
        paragraph = event.style.meta.get("paragraph")
        if isinstance(key, str) and isinstance(paragraph, str):
            self.post_message(self.AnnotationSelected(key, paragraph))


class PhasePane(Static):
    class LayerToggled(Message):
        def __init__(self, index: int) -> None:
            super().__init__()
            self.index = index

    def on_click(self, event: events.Click) -> None:
        index = event.style.meta.get("layer")
        if isinstance(index, int):
            self.post_message(self.LayerToggled(index))


Operation = Callable[
    [Callable[[ParagraphSnapshot], None], MessageStream, MessageStream], FinishedEvent | int
]
CheckpointReader = Callable[[], tuple[tuple[ParagraphSnapshot, ...], bool]]


@dataclass(frozen=True)
class SavedParagraphView:
    snapshots: tuple[ParagraphSnapshot, ...]
    selected_ordinal: int


class ReplayApp(App[int]):
    TITLE = "KoteKomi · Extraction intelligence"
    CSS = """
    Screen { background: #080e18; color: #dae8f5; }
    #title { height: 2; color: #63e6ee; text-style: bold; padding: 0 1; }
    #progress { height: auto; max-height: 5; padding: 0 1; }
    #body { height: 1fr; }
    #source-scroll { width: 2fr; border: round #1b6772; }
    #source { height: auto; padding: 0 1; }
    #inspector-scroll { width: 1fr; border: round #414477; }
    #inspector { height: auto; padding: 0 1; }
    #status { height: auto; max-height: 4; padding: 0 1; color: #80cbc4; }
    #error { height: auto; max-height: 4; padding: 0 1; color: #ff8a80; }
    #output { display: none; height: 1fr; border: round #414477; }
    .show-output #body { display: none; }
    .show-output #output { display: block; }
    .show-output #error { display: none; }
    .narrow #body { layout: vertical; }
    .narrow #source-scroll { width: 1fr; height: 2fr; }
    .narrow #inspector-scroll { width: 1fr; height: 1fr; }
    """
    BINDINGS = [
        Binding("q,ctrl+c", "quit", "Quit", priority=True),
        Binding("c", "copy_snapshot", "Copy summary"),
        Binding("r", "refresh_checkpoint", "Refresh saved evidence"),
        Binding("w", "output", "Output"),
        Binding("left_square_bracket", "paragraph(-1)", "Previous paragraph"),
        Binding("right_square_bracket", "paragraph(1)", "Next paragraph"),
        Binding("f", "follow", "Follow"),
        Binding("n,down", "annotation(1)", "Next annotation"),
        Binding("p,up", "annotation(-1)", "Previous annotation"),
        Binding("a", "assertion", "Assertions"),
        *[
            Binding(
                str(index + 1), f"layer({index})", f"{index + 1} {STAGE_LABELS[stage]}", show=False
            )
            for index, stage in enumerate(INSPECTION_LAYERS)
        ],
    ]

    def __init__(
        self,
        operation: Operation,
        *,
        mode: OperationMode,
        cancel: InspectionControlPort,
        clipboard: InspectionClipboardPort | None = None,
        initial_witness: InspectionRecord | None = None,
        saved_view: SavedParagraphView | None = None,
        running_checkpoint: bool = False,
        refresh_checkpoint: CheckpointReader | None = None,
    ) -> None:
        super().__init__()
        self.operation = operation
        self.cancel_operation = cancel
        self.clipboard_port: InspectionClipboardPort = clipboard or ClipboardAdapter(
            lambda text: self.call_from_thread(self.copy_to_clipboard, text)
        )
        self.mode: OperationMode = mode
        self._running_checkpoint = running_checkpoint
        self._read_checkpoint = refresh_checkpoint
        self._refreshing_checkpoint = False
        self._checkpoint_error = ""
        self.snapshots: dict[int, ParagraphSnapshot] = {}
        self.visible_stages = set(INSPECTION_LAYERS)
        self.selected_keys: dict[int, str | None] = {}
        self._initial_witness = initial_witness
        self.current: int | None = None
        self.latest: int | None = None
        self.following = True
        if saved_view is not None:
            self.current = saved_view.selected_ordinal
            self.following = False
            self._store_saved_snapshots(saved_view.snapshots)
        self.finished = False
        self.finished_event: FinishedEvent | None = None
        self.exit_requested = False
        self.operation_code = 0
        self._scroll_positions: dict[int, AnnotatedRow] = {}
        self._pending_scroll_anchor: AnnotatedRow | None = None
        self._scroll_restore_scheduled = False
        self._rendered_rows: tuple[AnnotatedRow, ...] = ()
        self._rendered_ordinal: int | None = None
        self._status_lines: list[str] = []
        self._operation_error = ""
        self._showing_output = False
        self._view_mounted = False
        self._color = os.environ.get("NO_COLOR") is None

    def compose(self) -> ComposeResult:
        yield Static("KOTEKOMI · EXTRACTION INTELLIGENCE", id="title")
        yield PhasePane("Preparing Source…", id="progress")
        with Horizontal(id="body"):
            with VerticalScroll(id="source-scroll"):
                yield SourcePane("Waiting for authoritative text…", id="source", markup=False)
            with VerticalScroll(id="inspector-scroll"):
                yield Static(
                    "Select an annotation to inspect its intelligence.",
                    id="inspector",
                    markup=False,
                )
        yield Static("", id="error", markup=False)
        yield RichLog(
            id="output", min_width=1, wrap=True, markup=False, highlight=False, auto_scroll=False
        )
        yield Static("Starting…", id="status", markup=False)
        yield Footer()

    def on_mount(self) -> None:
        self._view_mounted = True
        self._set_layout()
        self.query_one(SourcePane).focus()
        self._refresh_status()
        if self.current is not None:
            self.call_after_refresh(self._refresh_view)
        self._run_operation()

    @work(thread=True, exclusive=True)
    def _run_operation(self) -> None:
        out = MessageStream(self.post_message)
        err = MessageStream(self.post_message, is_error=True)

        def publish(snapshot: ParagraphSnapshot) -> None:
            self.post_message(ParagraphChanged(snapshot))

        try:
            result = self.operation(publish, out, err)
        except Exception as error:
            # Presentation/operation errors are visible; this worker must not kill the screen.
            err.write(f"Operation failed: {error}\n")
            result = 1
        finally:
            out.flush()
            err.flush()
        if not self.exit_requested:
            self.post_message(OperationFinished(result))

    def _set_layout(self, width: int | None = None) -> None:
        self.screen.set_class((self.size.width if width is None else width) < 100, "narrow")

    def on_resize(self, event: events.Resize) -> None:
        self._set_layout(event.size.width)
        if self._view_mounted:
            self.call_after_refresh(self._refresh_view)

    def on_paragraph_changed(self, event: ParagraphChanged) -> None:
        if not self.is_running:
            # A worker message may land after teardown starts; a closing view has no widgets.
            return
        snapshot = event.snapshot
        self._retain_witness(snapshot)
        self.snapshots[snapshot.ordinal] = snapshot
        self.latest = snapshot.ordinal
        if self.current is None or self.following:
            self._switch_paragraph(snapshot.ordinal)
        elif self.current == snapshot.ordinal:
            self._refresh_view()

    def _retain_witness(self, snapshot: ParagraphSnapshot) -> None:
        ordinal = snapshot.ordinal
        witness = self._initial_witness
        if witness is None:
            previous = self.snapshots.get(ordinal)
            key = self.selected_keys.get(ordinal)
            if previous is None or key is None:
                return
            old, new = previous.profile, snapshot.profile
            if (
                (previous.context and previous.context.ingestion_run_id)
                != (snapshot.context and snapshot.context.ingestion_run_id)
                or old.representation_id != new.representation_id
                or old.paragraph_node_id != new.paragraph_node_id
                or old.text_view_id != new.text_view_id
                or old.node_start_char != new.node_start_char
            ):
                self.selected_keys.pop(ordinal)
                return
            witness = next((item for item in old.records if item.key == key), None)
            if witness is None:
                return
            artifact = next((item for item in old.artifacts if item.stage == witness.stage), None)
            if (
                witness.record_type != "DocumentReference"
                and artifact is not None
                and artifact not in new.artifacts
            ):
                self.selected_keys.pop(ordinal)
                return
        next_key = next(
            (
                item.key
                for item in snapshot.profile.records
                if item.stage == witness.stage
                and item.record_id == witness.record_id
                and item.spans == witness.spans
                and (
                    witness.record_type != "DocumentReference"
                    or (item.record_type == witness.record_type and item.data == witness.data)
                )
            ),
            None,
        )
        if self._initial_witness is None or next_key is not None:
            self.selected_keys[ordinal] = next_key
            self._initial_witness = None

    def on_status_changed(self, event: StatusChanged) -> None:
        if not self.is_running:
            return
        # Keep complete output in a scrollable view; the footer is only a summary.
        self.query_one("#output", RichLog).write(Text.from_ansi(event.text))
        if event.is_error:
            self._operation_error = event.text
        else:
            self._status_lines.append(event.text)
            self._status_lines = self._status_lines[-3:]
        self._refresh_status()

    def action_output(self) -> None:
        self._showing_output = not self._showing_output
        self.screen.set_class(self._showing_output, "show-output")
        self.query_one("#title", Static).update(
            "KOTEKOMI · SESSION OUTPUT · w to return"
            if self._showing_output
            else "KOTEKOMI · EXTRACTION INTELLIGENCE"
        )
        if self._showing_output:
            self.query_one("#output", RichLog).focus()
        else:
            self.query_one(SourcePane).focus()
            self.call_after_refresh(self._refresh_view)

    def on_operation_finished(self, event: OperationFinished) -> None:
        if self.exit_requested or not self.is_running:
            return
        self.finished = True
        self.operation_code = event.code
        self.finished_event = event.finished
        self._refresh_view()
        self._refresh_status()

    def check_action(self, action: str, parameters: tuple[object, ...]) -> bool | None:
        if action == "refresh_checkpoint":
            return self._running_checkpoint and self._read_checkpoint is not None
        return super().check_action(action, parameters)

    def action_refresh_checkpoint(self) -> None:
        if (
            not self._running_checkpoint
            or self._read_checkpoint is None
            or self.current is None
            or not self.finished
            or self._refreshing_checkpoint
        ):
            return
        self._refreshing_checkpoint = True
        self._refresh_status()
        self._run_checkpoint_refresh(self._read_checkpoint)

    @work(group="checkpoint_refresh")
    async def _run_checkpoint_refresh(self, read: CheckpointReader) -> None:
        try:
            checkpoint = await asyncio.to_thread(read)
        except Exception as error:
            checkpoint = None
            self._checkpoint_error = str(error) or type(error).__name__
        if not self.is_running:
            return
        self._refreshing_checkpoint = False
        if checkpoint is not None:
            self._checkpoint_error = ""
            snapshots, self._running_checkpoint = checkpoint
            self._store_saved_snapshots(snapshots)
            if not self._running_checkpoint:
                self.following = False
            self.refresh_bindings()
        self._refresh_view()
        self._refresh_status()

    def _store_saved_snapshots(self, snapshots: tuple[ParagraphSnapshot, ...]) -> None:
        for snapshot in snapshots:
            if snapshot.ordinal == self.current or snapshot.ordinal in self.snapshots:
                self._retain_witness(snapshot)
            self.snapshots[snapshot.ordinal] = snapshot
        self.latest = max(self.snapshots)

    def _composition_failure(self) -> CompositionFailure | None:
        if not self.finished or self.finished_event is None:
            return None
        return self.finished_event.composition_failure

    def _refresh_status(self) -> None:
        failure = self._composition_failure()
        if failure is not None:
            terminal = (
                f"Source captured; composition failed · IngestionRun {failure.ingestion_run_id}"
            )
        else:
            operation_label = "Ingestion" if self.mode == "ingestion" else "Replay of saved results"
            terminal = (
                operation_label + (" complete" if self.operation_code == 0 else " failed")
                if self.finished
                else operation_label + " running"
            )
        if self._refreshing_checkpoint:
            terminal = "Refreshing saved evidence…"
        elif self._checkpoint_error:
            terminal = "Saved evidence unavailable · Press r to retry"
        elif self._running_checkpoint:
            paragraphs = "paragraphs" if len(self.snapshots) > 1 else "paragraph"
            terminal += f" · Saved {paragraphs} only (Ledger recorded the Run as running)"
        elif self._read_checkpoint is not None and self.finished:
            terminal += " · Run settled (coverage committed)"
        if self.finished:
            terminal += (
                " · Press q to exit"
                if self._checkpoint_error
                else " · Browse intelligence or press q to exit"
            )
        self.query_one("#status", Static).update(Text("\n".join([terminal, *self._status_lines])))
        self.query_one("#error", Static).update(Text("\n".join(self._visible_errors())))

    def _visible_errors(self) -> tuple[str, ...]:
        presentation_error = next(
            (
                f"Paragraph {item.ordinal + 1}: {item.error}"
                for item in reversed(tuple(self.snapshots.values()))
                if item.error
            ),
            "",
        )
        return tuple(
            text
            for text in (self._checkpoint_error, self._operation_error, presentation_error)
            if text
        )

    def _switch_paragraph(self, ordinal: int) -> None:
        pane = self.query_one("#source-scroll", VerticalScroll)
        changed = self.current != ordinal
        if changed and self.current is not None and self._rendered_rows:
            self._scroll_positions[self.current] = (
                self._pending_scroll_anchor
                or self._rendered_rows[min(int(pane.scroll_y), len(self._rendered_rows) - 1)]
            )
        self.current = ordinal
        if changed:
            self._pending_scroll_anchor = self._scroll_positions.get(
                ordinal, AnnotatedRow(Text(), 0, 0)
            )
        self._refresh_view()

    def _restore_scroll(self) -> None:
        self._scroll_restore_scheduled = False
        anchor = self._pending_scroll_anchor
        self._pending_scroll_anchor = None
        if anchor is None:
            return
        target = next(
            (
                index
                for index, row in enumerate(self._rendered_rows)
                if anchor.annotation_key is not None and row.annotation_key == anchor.annotation_key
            ),
            None,
        )
        if target is None:
            target = next(
                (
                    index
                    for index, row in enumerate(self._rendered_rows)
                    if row.annotation_key is None
                    and (
                        row.source_start <= anchor.source_start < row.source_end
                        or row.source_start == row.source_end == anchor.source_start
                    )
                ),
                0,
            )
        self.query_one("#source-scroll", VerticalScroll).scroll_to(
            y=target, animate=False, immediate=True
        )

    def _refresh_view(self, preserve_scroll: bool = True) -> None:
        if self._showing_output:
            return
        if not self.is_running:
            return
        if self.current is None or not self._view_mounted:
            return
        if self._checkpoint_error:
            self.query_one(SourcePane).update("Saved paragraph evidence is unavailable.")
            self.query_one("#progress", Static).update("")
            self.query_one("#inspector", Static).update("")
            return
        snapshot = self.snapshots[self.current]
        visible = [
            item
            for item in profile_annotations(snapshot.profile)
            if item.stage in self.visible_stages
        ]
        key = self.selected_keys.get(self.current)
        if key is not None and not any(item.key == key for item in visible):
            key = None
            self.selected_keys[self.current] = None
        if key is None:
            assertion_keys = {
                f"composition:{item.event_id}"
                for item in snapshot.profile.composition
                if item.assertion is not None
            }
            preferred = next(
                (item for item in visible if item.key in assertion_keys),
                None,
            )
            if preferred is not None:
                key = preferred.key
                self.selected_keys[self.current] = key
        selected = next((item for item in visible if item.key == key), None)
        source = self.query_one(SourcePane)
        pane = self.query_one("#source-scroll", VerticalScroll)
        anchor = self._pending_scroll_anchor
        if not preserve_scroll:
            anchor = self._pending_scroll_anchor = None
        elif anchor is None and self._rendered_ordinal == self.current and self._rendered_rows:
            anchor = self._rendered_rows[min(int(pane.scroll_y), len(self._rendered_rows) - 1)]
        width = max(2, source.content_size.width)
        statuses = phase_statuses(snapshot.profile, snapshot.status, self.finished)
        context = snapshot.context
        artifacts = {
            handle.stage: handle
            for handle in snapshot.profile.artifacts
            if context is not None
            and snapshot.profile.text_view_id is not None
            and snapshot.error is None
            and statuses.get(handle.stage) == "complete"
        }
        rows = annotated_rows(
            snapshot.profile,
            self.visible_stages,
            width,
            key,
            color=self._color,
            evidence_stages=artifacts.keys(),
        )
        self._rendered_rows, self._rendered_ordinal = rows, self.current
        content = Text(no_wrap=True)
        for index, row in enumerate(rows):
            if index:
                content.append("\n")
            content.append_text(row.text)
        source.update(content)
        if anchor is not None:
            self._pending_scroll_anchor = anchor
            if not self._scroll_restore_scheduled:
                self._scroll_restore_scheduled = True
                self.call_after_refresh(self._restore_scroll)
        composition_status = "not run" if self.finished else "pending"
        if self._read_checkpoint is not None:
            composition_status = "pending" if self._running_checkpoint else "not saved"
        statuses[COMPOSITION_LAYER] = (
            "received" if snapshot.profile.composition else composition_status
        )
        inspector = (
            "Select a Source span or annotation label. Use n / p to cycle annotations."
            "\n\nPhase results:\n"
            + "\n".join(f"{STAGE_LABELS[stage]}: {statuses[stage]}" for stage in INSPECTION_LAYERS)
        )
        if selected is not None:
            record = next(
                (item for item in snapshot.profile.records if item.key == selected.key), None
            )
            source_owned = record is not None and record.record_type == "DocumentReference"
            result_label = (
                "Source evidence"
                if source_owned
                else "Inspection result"
                if selected.stage == COMPOSITION_LAYER
                else "Phase result"
            )
            result_status = "source bound" if source_owned else statuses[selected.stage]
            inspector = (
                f'{selected.label}\n\nSource: "{selected.span.text}"\n'
                f"Range: {selected.span.start}:{selected.span.end}\n"
                f"{result_label}: {result_status}\n\n{selected.details}"
            )
            artifact = artifacts.get(selected.stage)
            if source_owned:
                start = snapshot.profile.node_start_char + selected.span.start
                end = snapshot.profile.node_start_char + selected.span.end
                inspector += (
                    f"\n\nSource authority · {snapshot.profile.representation_id}\n"
                    f"TextView: {snapshot.profile.text_view_id} · {start}:{end}"
                )
            elif artifact is not None and context is not None:
                start = snapshot.profile.node_start_char + selected.span.start
                end = snapshot.profile.node_start_char + selected.span.end
                inspector += (
                    f"\n\nArchive evidence · {artifact.output_id}\n"
                    f"Binding: {'paragraph receipt' if context.receipt_id else 'live snapshot'}\n"
                    f"IngestionRun: {context.ingestion_run_id}\n"
                    f"Representation: {snapshot.profile.representation_id}\n"
                    f"Paragraph: {snapshot.profile.paragraph_node_id}\n"
                    f"TextView: {snapshot.profile.text_view_id} · {start}:{end}\n"
                    f"Artifact: {artifact.path}\n"
                    f"SHA-256: {artifact.sha256}"
                )
        self.query_one("#inspector", Static).update(Text(inspector))
        progress = Text(
            f"Paragraph {snapshot.ordinal + 1}/{snapshot.total} · {snapshot.status}"
            + (" · reused" if snapshot.receipt_reused else "")
            + (" · " + ", ".join(snapshot.gap_reasons) if snapshot.gap_reasons else "")
            + " · "
            f"{'following' if self.following else 'browsing'}\n"
        )
        assertions = sum(item.assertion is not None for item in snapshot.profile.composition)
        holds = len(snapshot.profile.composition) - assertions
        if snapshot.profile.composition:
            progress.append(f"{assertions} Assertion(s), {holds} held Event(s) · a to inspect\n")
        for index, stage in enumerate(INSPECTION_LAYERS):
            state = statuses[stage]
            mark = {
                "complete": "✓",
                "received": "✓",
                "pending": "·",
                "not run": "—",
                "not saved": "—",
            }.get(state, "!")
            token = Text(
                f"{index + 1} {STAGE_LABELS[stage]}{mark}"
                + (" [off]" if stage not in self.visible_stages else "")
            )
            token.stylize(
                Style(
                    color=STAGE_COLORS[stage] if self._color else None,
                    dim=stage not in self.visible_stages,
                    meta={"layer": index},
                )
            )
            if index:
                progress.append("  ")
            progress.append_text(token)
        self.query_one("#progress", Static).update(progress)
        self._refresh_status()

    def on_phase_pane_layer_toggled(self, event: PhasePane.LayerToggled) -> None:
        self.action_layer(event.index)

    def on_source_pane_annotation_selected(self, event: SourcePane.AnnotationSelected) -> None:
        if (
            self.current is not None
            and self.snapshots[self.current].profile.paragraph_node_id == event.paragraph_node_id
        ):
            self._select_annotation(event.key)

    def _select_annotation(self, key: str) -> None:
        if self.current is None or self._checkpoint_error:
            return
        self.selected_keys[self.current] = key
        self._refresh_view(preserve_scroll=False)
        source = self.query_one(SourcePane)
        snapshot = self.snapshots[self.current]
        rows = annotated_rows(
            snapshot.profile,
            self.visible_stages,
            max(2, source.content_size.width),
            key,
            color=self._color,
        )
        row = next((index for index, item in enumerate(rows) if item.annotation_key == key), None)
        if row is not None:
            pane = self.query_one("#source-scroll", VerticalScroll)
            if row < pane.scroll_y or row >= pane.scroll_y + pane.content_size.height:
                pane.scroll_to(y=max(0, row - 1), animate=False)

    def action_annotation(self, direction: int) -> None:
        if self.current is None:
            return
        keys = [
            item.key
            for item in profile_annotations(self.snapshots[self.current].profile)
            if item.stage in self.visible_stages
        ]
        if not keys:
            return
        key = self.selected_keys.get(self.current)
        index = keys.index(key) if key in keys else (-1 if direction > 0 else 0)
        self._select_annotation(keys[(index + direction) % len(keys)])

    def action_assertion(self) -> None:
        if self.current is None:
            return
        profile = self.snapshots[self.current].profile
        preferred = {
            f"composition:{item.event_id}"
            for item in profile.composition
            if item.assertion is not None
        }
        keys = [
            item.key
            for item in profile_annotations(profile)
            if item.stage == COMPOSITION_LAYER and (not preferred or item.key in preferred)
        ]
        if not keys:
            self._status_lines.append("No composition outcomes recorded for this paragraph.")
            self._status_lines = self._status_lines[-3:]
            self._refresh_status()
            return
        self.visible_stages.add(COMPOSITION_LAYER)
        key = self.selected_keys.get(self.current)
        index = keys.index(key) if key in keys else -1
        self._select_annotation(keys[(index + 1) % len(keys)])

    def action_layer(self, index: int) -> None:
        stage = INSPECTION_LAYERS[index]
        if stage in self.visible_stages:
            self.visible_stages.remove(stage)
        else:
            self.visible_stages.add(stage)
        self._refresh_view()

    def action_paragraph(self, direction: int) -> None:
        if self.current is None:
            return
        ordinals = sorted(self.snapshots)
        index = ordinals.index(self.current)
        target = max(0, min(len(ordinals) - 1, index + direction))
        self.following = False
        self._switch_paragraph(ordinals[target])

    def action_follow(self) -> None:
        self.following = not self.following
        if self.following and self.latest is not None:
            self._switch_paragraph(self.latest)
        else:
            self._refresh_view()

    async def action_copy_snapshot(self) -> None:
        if self._refreshing_checkpoint:
            self.notify("Wait for saved evidence to finish refreshing.", severity="warning")
            return
        if self.current is None or self._checkpoint_error:
            message = (
                "No verified paragraph is available to copy."
                if self._checkpoint_error
                else "No paragraph is available to copy yet."
            )
            self.notify(message, severity="warning")
            return
        snapshot = self.snapshots[self.current]
        failure = self._composition_failure()
        status: OperationStatus
        if failure is not None:
            status = "source_captured_composition_failed"
        elif self.finished:
            status = "complete" if self.operation_code == 0 else "failed"
        else:
            status = "running"
        try:
            captured = build_debug_summary(
                snapshot.profile,
                ordinal=snapshot.ordinal,
                paragraph_status=snapshot.status,
                operation=SnapshotOperation(
                    mode=self.mode,
                    status=status,
                    exit_code=self.operation_code if self.finished else None,
                    ingestion_run_id=failure.ingestion_run_id if failure is not None else None,
                ),
                visible_stages=self.visible_stages,
                selected_key=self.selected_keys.get(self.current),
                context=snapshot.context,
                errors=self._visible_errors(),
            )
            payload = captured.clipboard_json()
            message = await asyncio.to_thread(self.clipboard_port.copy, payload)
            self.notify(
                f"{message}: paragraph {captured.paragraph_ordinal + 1} · "
                f"{sum(len(rows) for rows in captured.records.values())} records"
            )
        except (OSError, ValueError, subprocess.SubprocessError) as error:
            self.notify(f"Snapshot copy failed: {error}", severity="error")

    async def action_quit(self) -> None:
        if self.finished:
            self.exit(self.operation_code)
        else:
            self.exit_requested = True
            self.operation_code = 130
            try:
                self.cancel_operation()
            finally:
                self.exit(130)
