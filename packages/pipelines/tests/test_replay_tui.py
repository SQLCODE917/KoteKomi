"""Headless interaction, worker lifecycle, and terminal geometry regressions."""

from __future__ import annotations

import asyncio
import hashlib
import json
import subprocess
from collections.abc import Callable
from dataclasses import replace
from threading import Event

import pytest
from kotekomi_adapters.extraction_view.render import annotated_rows, profile_annotations
from kotekomi_adapters.extraction_view.tui import (
    MessageStream,
    OperationFinished,
    ReplayApp,
    SourcePane,
)
from kotekomi_application.composition_inspection import COMPOSITION_LAYER
from kotekomi_application.ingestion_debug_summary import DebugSummary
from kotekomi_application.ingestion_inspection import (
    ArtifactHandle,
    CompositionAnnotation,
    InspectionContext,
    InspectionRecord,
    ParagraphAnnotationProfile,
    ParagraphSnapshot,
    ReferenceAnnotation,
    ReferenceTargetAnnotation,
    Span,
)
from rich.text import Text
from textual.binding import Binding
from textual.containers import VerticalScroll
from textual.widgets import RichLog, Static

from packages.pipelines.tests.test_replay_reader import example_profile


def content(app: ReplayApp, selector: str) -> str:
    visual = app.query_one(selector, Static).content
    assert isinstance(visual, Text)
    return visual.plain


class _RecordingClipboard:
    """Clipboard Port stand-in that keeps each copied debug snapshot."""

    def __init__(self) -> None:
        self.payloads: list[str] = []

    def copy(self, text: str) -> str:
        self.payloads.append(text)
        return "Copied snapshot"


class _CompletionObservingApp(ReplayApp):
    """ReplayApp that signals after the completion handler has finished."""

    completion_handled: Event

    def on_operation_finished(self, event: OperationFinished) -> None:
        super().on_operation_finished(event)
        self.completion_handled.set()


class _LateCompletionApp(ReplayApp):
    """ReplayApp that delivers a completion after its screen has been unmounted."""

    async def _close_all(self) -> None:
        await super()._close_all()
        # The shutting-down app has detached widgets but an open queue, so this message is
        # dispatched after teardown unless the completion handler respects the lifecycle.
        self.post_message(OperationFinished(0))


def _profile_with_held_composition(
    hold_reason: str = "awaiting_acceptance",
) -> ParagraphAnnotationProfile:
    base = example_profile()
    trigger = next(item for item in base.events if item.event_id == "event_1").trigger_span
    held = CompositionAnnotation(
        event_id="event_1",
        status="held",
        source_text_sha256=hashlib.sha256(base.text.encode()).hexdigest(),
        span=trigger,
        hold_reason=hold_reason,
    )
    return replace(
        base,
        composition=(held,),
        present_stages=frozenset({*base.present_stages, COMPOSITION_LAYER}),
    )


def _profile_without_events() -> ParagraphAnnotationProfile:
    return ParagraphAnnotationProfile(
        text="No Event recorded here.",
        representation_id="rep_quiet",
        paragraph_node_id="node_quiet",
        node_start_char=0,
        text_view_id="view_quiet",
        segments=(),
        mentions=(),
        references=(),
        groundings=(),
        triggers=(),
        events=(),
        standing_facts=(),
        present_stages=frozenset(),
    )


def test_layers_selection_resize_and_completion_stay_inspectable() -> None:
    profile = example_profile()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, profile, "complete"))
        out.write("Ingestion run: igr_example\n")
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="replay", cancel=lambda: None)
        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause()
            assert app.finished
            assert "Browse intelligence" in content(app, "#status")
            source = content(app, "#source")
            assert "Mention · organization" in source
            assert "Grounding · Acme Corporation" in source
            assert "Proposal · Organization, Event" in source
            await pilot.press("n")
            assert app.selected_keys[0] == "hp1_mentions:0"
            assert 'Source: "Acme Corp"' in content(app, "#inspector")
            await pilot.press("3")
            assert "Grounding ·" not in content(app, "#source")
            assert app.selected_keys[0] == "hp1_mentions:0"
            await pilot.press("3")
            assert "Grounding ·" in content(app, "#source")
            await pilot.resize_terminal(50, 20)
            await pilot.pause()
            assert app.screen.has_class("narrow")
            assert app.selected_keys[0] == "hp1_mentions:0"
            await pilot.press("q")
            assert app.return_value == 0

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("stage_status", "error"),
    [("blocked", None), ("complete", "Presentation error: archive evidence changed")],
)
def test_failed_stage_does_not_offer_an_inline_evidence_link(
    stage_status: str, error: str | None
) -> None:
    profile = replace(
        example_profile(),
        stage_statuses=(("hp1_mentions", stage_status),),
        artifacts=(ArtifactHandle("hp1_mentions", "hxp_fixture", "archive/fixture", "0" * 64),),
    )

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(
            ParagraphSnapshot(
                0, 1, profile, error=error, context=InspectionContext("igr_fixture", ".")
            )
        )
        return 1

    async def scenario() -> None:
        app = ReplayApp(operation, mode="ingestion", cancel=lambda: None)
        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause()
            await pilot.press("2", "3", "4", "5", "6", "7", "8")
            assert await pilot.click(SourcePane, offset=(2, 0))
            assert app.selected_keys.get(0) is None
            await pilot.press("n")
            assert app.selected_keys[0] == "hp1_mentions:0"
            assert "Archive evidence" not in content(app, "#inspector")

    asyncio.run(scenario())


def test_captured_source_with_failed_composition_reports_the_retained_run() -> None:
    from kotekomi_application.ingestion_execution import (
        CompositionFailure,
        FinishedEvent,
    )

    profile = example_profile()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> FinishedEvent:
        publish(ParagraphSnapshot(0, 1, profile, "complete"))
        err.write("Composition pass failed: fixture composition outage\n")
        return FinishedEvent(
            code=0,
            composition_failure=CompositionFailure(
                ingestion_run_id="igr_retained",
                diagnostic="fixture composition outage",
            ),
        )

    async def scenario() -> None:
        clipboard = _RecordingClipboard()
        app = ReplayApp(operation, mode="ingestion", cancel=lambda: None, clipboard=clipboard)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            assert app.finished and app.operation_code == 0
            status = content(app, "#status")
            assert "Source captured; composition failed" in status
            assert "IngestionRun igr_retained" in status
            assert "Ingestion complete" not in status
            assert "Composition pass failed: fixture composition outage" in content(app, "#error")
            assert "Mention ·" in content(app, "#source")
            assert "Assertions: not run" in content(app, "#inspector")
            assert "failed" not in content(app, "#inspector")
            await pilot.press("c")
            await pilot.pause()
            captured = DebugSummary.model_validate_json(clipboard.payloads[-1])
            assert captured.operation.status == "source_captured_composition_failed"
            assert captured.operation.exit_code == 0
            assert captured.operation.ingestion_run_id == "igr_retained"
            assert "Composition pass failed: fixture composition outage" in captured.errors
            await pilot.press("q")
            assert app.return_value == 0

    asyncio.run(scenario())


def test_held_composition_success_still_reports_completion() -> None:
    profile = _profile_with_held_composition()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, profile, "complete"))
        return 0

    async def scenario() -> None:
        clipboard = _RecordingClipboard()
        app = ReplayApp(operation, mode="ingestion", cancel=lambda: None, clipboard=clipboard)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            assert "Ingestion complete" in content(app, "#status")
            assert "0 Assertion(s), 1 held Event(s)" in content(app, "#progress")
            await pilot.press("c")
            await pilot.pause()
            captured = DebugSummary.model_validate_json(clipboard.payloads[-1])
            assert captured.operation.status == "complete"
            assert captured.operation.ingestion_run_id is None

    asyncio.run(scenario())


def test_saved_composition_outcome_survives_the_run_failure() -> None:
    from kotekomi_application.ingestion_execution import (
        CompositionFailure,
        FinishedEvent,
    )

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> FinishedEvent:
        publish(ParagraphSnapshot(0, 2, _profile_without_events(), "complete"))
        publish(
            ParagraphSnapshot(
                1, 2, _profile_with_held_composition("artifact_persistence_failed"), "complete"
            )
        )
        err.write("Composition pass failed: fixture token write failure\n")
        return FinishedEvent(
            code=0,
            composition_failure=CompositionFailure(
                ingestion_run_id="igr_retained",
                diagnostic="fixture token write failure",
            ),
        )

    async def scenario() -> None:
        clipboard = _RecordingClipboard()
        app = ReplayApp(operation, mode="ingestion", cancel=lambda: None, clipboard=clipboard)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            assert app.current == 1
            assert "Source captured; composition failed" in content(app, "#status")
            assert "Assertions: received" in content(app, "#inspector")
            assert "0 Assertion(s), 1 held Event(s)" in content(app, "#progress")
            await pilot.press("c")
            await pilot.pause()
            saved = DebugSummary.model_validate_json(clipboard.payloads[-1])
            assert saved.operation.status == "source_captured_composition_failed"
            assert saved.records["composition"][0].data["hold_reason"] == (
                "artifact_persistence_failed"
            )
            await pilot.press("left_square_bracket")
            await pilot.pause()
            assert app.current == 0
            assert "Assertions: not run" in content(app, "#inspector")
            assert "failed" not in content(app, "#inspector")
            await pilot.press("c")
            await pilot.pause()
            quiet = DebugSummary.model_validate_json(clipboard.payloads[-1])
            assert "composition" not in quiet.records
            assert quiet.operation.status == "source_captured_composition_failed"

    asyncio.run(scenario())


def test_captured_composition_failure_requires_the_retained_run() -> None:
    from kotekomi_application.ingestion_debug_summary import SnapshotOperation

    with pytest.raises(ValueError):
        SnapshotOperation(
            mode="ingestion",
            status="source_captured_composition_failed",
            exit_code=1,
            ingestion_run_id="igr_retained",
        )
    with pytest.raises(ValueError):
        SnapshotOperation(
            mode="ingestion",
            status="source_captured_composition_failed",
            exit_code=0,
        )


def test_long_frames_scroll_and_selection_survives_new_phase() -> None:
    profile = example_profile()
    profile = replace(profile, text=profile.text + "\n" + ("source line\n" * 80))
    first = replace(profile, present_stages=frozenset({"hp1_mentions"}))
    original = profile.records[0]
    other_span = profile.triggers[0].span
    profile = replace(
        profile,
        mentions=(replace(profile.mentions[0], span=other_span), *profile.mentions),
        records=(
            replace(original, record_id="mnc_reordered", spans=(other_span,)),
            replace(original, key="hp1_mentions:1"),
            *profile.records[1:],
        ),
    )
    advance = Event()
    posted = Event()
    completed = Event()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, first))
        posted.set()
        assert advance.wait(5)
        publish(ParagraphSnapshot(0, 1, profile, "complete"))
        completed.set()
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="replay", cancel=lambda: None, initial_witness=original)
        async with app.run_test(size=(80, 24)) as pilot:
            try:
                assert await asyncio.to_thread(posted.wait, 2)
                await pilot.pause()
                assert 'Source: "Acme Corp"' in content(app, "#inspector")
                pane = app.query_one("#source-scroll", VerticalScroll)
                pane.scroll_to(y=25, animate=False)
                await pilot.pause()
                before = pane.scroll_y
                assert before > 0
                width = app.query_one(SourcePane).content_size.width
                before_offset = annotated_rows(first, app.visible_stages, width)[
                    int(before)
                ].source_start
                advance.set()
                assert await asyncio.to_thread(completed.wait, 2)
                await pilot.pause()
                assert app.selected_keys[0] == "hp1_mentions:1"
                assert 'Source: "Acme Corp"' in content(app, "#inspector")
                assert "Record: mnc_fixture" in content(app, "#inspector")
                after_rows = annotated_rows(profile, app.visible_stages, width)
                assert after_rows[int(pane.scroll_y)].source_start == before_offset
                assert "Grounding ·" in content(app, "#source")
                assert "\033" not in content(app, "#source")
                await pilot.resize_terminal(45, 18)
                await pilot.pause()
                assert pane.max_scroll_y > 0
            finally:
                advance.set()

    asyncio.run(scenario())


def test_browsing_pauses_follow_and_can_resume_latest_paragraph() -> None:
    profile = example_profile()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 2, profile, "complete"))
        publish(ParagraphSnapshot(1, 2, profile, "complete"))
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="replay", cancel=lambda: None)
        async with app.run_test(size=(110, 30)) as pilot:
            await pilot.pause()
            assert app.current == 1
            await pilot.press("left_square_bracket")
            assert app.current == 0
            assert not app.following
            await pilot.press("f")
            assert app.following
            assert app.current == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("key", ["q", "ctrl+c"])
def test_quit_during_worker_execution_cancels_and_returns_promptly(key: str) -> None:
    advance = Event()
    posted = Event()
    worker_finished = Event()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, example_profile()))
        posted.set()
        assert advance.wait(5)
        err.write("A typed ingestion failure\n")
        worker_finished.set()
        return 7

    async def scenario() -> None:
        app = ReplayApp(operation, mode="replay", cancel=advance.set)
        try:
            async with app.run_test() as pilot:
                assert await asyncio.to_thread(posted.wait, 2)
                await pilot.pause()
                await pilot.press(key)
                assert app.exit_requested
                assert not app.finished
                assert advance.is_set()
                assert app.operation_code == app.return_value == 130
        finally:
            advance.set()
            assert await asyncio.to_thread(worker_finished.wait, 5)

    asyncio.run(scenario())


def test_worker_failure_remains_visible_and_final_view_is_retained() -> None:
    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, example_profile()))
        raise ValueError("fixture failure")

    async def scenario() -> None:
        app = ReplayApp(operation, mode="ingestion", cancel=lambda: None)
        async with app.run_test() as pilot:
            await pilot.pause()
            assert app.finished and app.operation_code == 1
            assert "Ingestion failed" in content(app, "#status")
            assert "captured" not in content(app, "#status")
            assert "fixture failure" in content(app, "#error")
            assert "Mention ·" in content(app, "#source")
            await pilot.press("q")
            assert app.return_value == 1

    asyncio.run(scenario())


def test_mouse_selects_annotation_and_monochrome_keeps_labels(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("NO_COLOR", "1")
    profile = example_profile()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, profile, "complete"))
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="replay", cancel=lambda: None)
        async with app.run_test(size=(120, 32)) as pilot:
            await pilot.pause()
            assert await pilot.click(SourcePane, offset=(3, 1))
            await pilot.pause()
            assert app.selected_keys[0] == "hp1_mentions:0"
            rows = annotated_rows(profile, profile.present_stages, 100, color=False)
            labels = [row for row in rows if row.annotation_key]
            assert len(labels) == len(profile_annotations(profile))
            assert all(
                span.style.color is None
                for row in labels
                for span in row.text.spans
                if not isinstance(span.style, str)
            )

    asyncio.run(scenario())


@pytest.mark.parametrize("remote_mac", [False, True])
def test_copy_exports_browsed_paragraph_layers_selection_and_viewport(
    monkeypatch: pytest.MonkeyPatch,
    remote_mac: bool,
) -> None:
    from kotekomi_adapters.extraction_view import clipboard

    monkeypatch.setattr(clipboard, "platform", "darwin" if remote_mac else "linux")
    if remote_mac:
        monkeypatch.setenv("SSH_CONNECTION", "fixture remote session")
    profile = example_profile()
    profile = replace(profile, text=profile.text + "\n" + ("Unicode café 🐈\tline\n" * 80))

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 2, profile, "complete"))
        publish(ParagraphSnapshot(1, 2, example_profile(), "complete"))
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="replay", cancel=lambda: None)
        async with app.run_test(size=(100, 24)) as pilot:
            await pilot.pause()
            assert "Replay of saved results complete" in content(app, "#status")
            await pilot.press("left_square_bracket", "3", "n", "n")
            pane = app.query_one("#source-scroll", VerticalScroll)
            pane.scroll_to(y=25, animate=False)
            await pilot.pause()
            await pilot.press("c")
            captured = DebugSummary.model_validate_json(app.clipboard)
            assert captured.paragraph_ordinal == app.current == 0
            assert app.latest == 1
            assert captured.source.text == profile.text
            assert captured.operation.mode == "replay"
            assert captured.operation.status == "complete"
            assert captured.operation.exit_code == 0
            assert captured.selected_record_id == "ref_fixture"
            assert "hp3_grounding" not in captured.records
            assert "hp2_references" in captured.records
            assert not next(p for p in captured.phases if p.stage == "hp3_grounding").enabled
            assert "view" not in json.loads(app.clipboard)
            assert "\033" not in app.clipboard
            for binding in app.BINDINGS:
                assert isinstance(binding, Binding)
                assert binding.key != "s"

    asyncio.run(scenario())


def test_native_mac_copy_freezes_running_state_and_keeps_ingestion_active(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_adapters.extraction_view import clipboard

    monkeypatch.setattr(clipboard, "platform", "darwin")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    payloads: list[str] = []

    def pbcopy(
        command: list[str], *, input: str, encoding: str, check: bool, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        assert command == ["pbcopy"]
        assert encoding == "utf-8" and check and timeout == 2
        payloads.append(input)
        return subprocess.CompletedProcess(command, 0)

    monkeypatch.setattr(subprocess, "run", pbcopy)
    advance, posted = Event(), Event()
    profile = example_profile()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, profile))
        posted.set()
        assert advance.wait(5)
        publish(
            ParagraphSnapshot(0, 1, replace(profile, text=profile.text + " Updated."), "complete")
        )
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="ingestion", cancel=lambda: None)
        async with app.run_test() as pilot:
            try:
                assert await asyncio.to_thread(posted.wait, 2)
                await pilot.pause()
                assert "Ingestion running" in content(app, "#status")
                await pilot.press("c")
                assert len(payloads) == 1
                captured = DebugSummary.model_validate_json(payloads[0])
                assert captured.operation.mode == "ingestion"
                assert captured.operation.status == "running"
                assert captured.operation.exit_code is None
                assert not app.finished and not app.exit_requested
                advance.set()
                await pilot.pause()
                assert app.finished
                assert "Ingestion complete" in content(app, "#status")
                assert app.snapshots[0].profile.text.endswith(" Updated.")
                assert captured.source.text == profile.text
                assert json.loads(payloads[0])["operation"]["status"] == "running"
            finally:
                advance.set()

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["unavailable", "timeout"])
def test_clipboard_failure_is_visible_and_does_not_change_operation(
    monkeypatch: pytest.MonkeyPatch, failure: str
) -> None:
    from kotekomi_adapters.extraction_view import clipboard

    monkeypatch.setattr(clipboard, "platform", "darwin")
    monkeypatch.delenv("SSH_CONNECTION", raising=False)
    monkeypatch.delenv("SSH_TTY", raising=False)
    notices: list[tuple[str, str]] = []

    def pbcopy(
        command: list[str], *, input: str, encoding: str, check: bool, timeout: int
    ) -> subprocess.CompletedProcess[str]:
        if failure == "timeout":
            raise subprocess.TimeoutExpired(command, timeout)
        raise FileNotFoundError("pbcopy unavailable")

    def notify(message: str, *, severity: str = "information") -> None:
        notices.append((message, severity))

    monkeypatch.setattr(subprocess, "run", pbcopy)

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, example_profile(), "complete", "A presentation failure"))
        return 7

    async def scenario() -> None:
        app = ReplayApp(operation, mode="replay", cancel=lambda: None)
        monkeypatch.setattr(app, "notify", notify)
        async with app.run_test() as pilot:
            await pilot.pause()
            await pilot.press("c")
            assert notices[-1][0].startswith("Snapshot copy failed:")
            assert notices[-1][1] == "error"
            assert app.finished and app.operation_code == 7
            assert "Mention ·" in content(app, "#source")
            assert "A presentation failure" in content(app, "#error")
            await pilot.press("q")
            assert app.return_value == 7

    asyncio.run(scenario())


def test_copy_before_source_arrives_reports_no_paragraph(monkeypatch: pytest.MonkeyPatch) -> None:
    advance = Event()
    notices: list[str] = []

    def notify(message: str, *, severity: str = "information") -> None:
        notices.append(message)

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        assert advance.wait(5)
        return 0

    async def scenario() -> None:
        app = _CompletionObservingApp(operation, mode="replay", cancel=lambda: None)
        app.completion_handled = Event()
        monkeypatch.setattr(app, "notify", notify)
        async with app.run_test() as pilot:
            try:
                await pilot.press("c")
                assert notices == ["No paragraph is available to copy yet."]
                assert app.clipboard == ""
                assert not app.exit_requested
                assert not app.finished
                advance.set()
                assert await asyncio.to_thread(app.completion_handled.wait, 5)
                await pilot.pause()
                assert app.finished and app.operation_code == 0
                assert "Replay of saved results complete" in content(app, "#status")
            finally:
                advance.set()

    asyncio.run(scenario())


def test_completion_delivered_during_teardown_is_not_rendered() -> None:
    advance = Event()
    worker_finished = Event()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        assert advance.wait(5)
        worker_finished.set()
        return 0

    async def scenario() -> None:
        app = _LateCompletionApp(operation, mode="replay", cancel=lambda: None)
        try:
            async with app.run_test() as pilot:
                await pilot.pause()
                assert not app.finished
            # The completion was queued for a closing view; it must not reach detached widgets
            # or record a finished state after teardown.
            assert not app.finished
        finally:
            advance.set()
            assert await asyncio.to_thread(worker_finished.wait, 5)

    asyncio.run(scenario())


def test_warning_block_remains_readable_in_output_after_later_statuses() -> None:
    warning = (
        "/models/classifier.py:123: UserWarning: The checkpoint has unused pooler weights.\n"
        "  warnings.warn(\n"
    )
    advance = Event()
    posted = Event()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(ParagraphSnapshot(0, 1, example_profile(), "complete"))
        err.write(warning)
        for index in range(8):
            out.write(f"Later status {index}\n")
        posted.set()
        assert advance.wait(5)
        err.write("/models/second.py:456: RuntimeWarning: A second warning.\n  warnings.warn(\n")
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="ingestion", cancel=advance.set)
        async with app.run_test(size=(60, 20)) as pilot:
            try:
                assert await asyncio.to_thread(posted.wait, 2)
                await pilot.pause()
                assert content(app, "#error") == warning.rstrip("\n")
                assert "warnings.warn(" not in content(app, "#status")
                await pilot.press("w")
                await pilot.pause()
                assert app.screen.has_class("show-output")
                log = app.query_one("#output", RichLog)
                output = "\n".join(line.text for line in log.lines)
                assert "/models/classifier.py:123:" in output
                assert "UserWarning:" in output
                assert "unused pooler weights." in " ".join(output.split())
                assert "warnings.warn(" in output
                assert "Later status 7" in output
                advance.set()
                for _ in range(30):
                    await pilot.pause(0.05)
                    if app.finished:
                        break
                assert app.finished
                output = "\n".join(line.text for line in log.lines)
                assert "/models/second.py:456:" in output
                assert "A second warning." in " ".join(output.split())
                assert "Ingestion complete" in content(app, "#status")
                await pilot.press("w")
                assert not app.screen.has_class("show-output")
                await pilot.pause()
                assert "Mention ·" in content(app, "#source")
                await pilot.press("q")
                assert app.return_value == 0
            finally:
                advance.set()

    asyncio.run(scenario())


def test_source_citation_selection_remaps_when_hp2_semantic_rows_arrive() -> None:
    base = example_profile()
    text = base.text + " [1]"
    span = Span(len(base.text) + 1, len(text), "[1]")
    citation = ReferenceAnnotation(
        source_span=span,
        targets=(
            ReferenceTargetAnnotation(
                "nod_bibliography", "view_1", 100, 118, "1. Fixture source.", None
            ),
        ),
        kind="citation",
        status="source_bound",
        reason="Source link, not semantic assertion.",
        source_reference_id="drf_fixture_1",
    )
    record = InspectionRecord(
        "hp2_references:0",
        "hp2_references",
        "drf_fixture_1",
        "DocumentReference",
        (span,),
        {
            "authority": "named_page_printed_label_corroboration",
            "source_bundle_sha256": "a" * 64,
            "source_reference_sha256": "b" * 64,
        },
        ("nod_bibliography",),
    )
    first = replace(
        base,
        text=text,
        mentions=(),
        references=(),
        source_citations=(citation,),
        groundings=(),
        triggers=(),
        events=(),
        standing_facts=(),
        proposal_plan=(),
        composition=(),
        present_stages=frozenset(),
        records=(record,),
        artifacts=(),
        stage_statuses=(),
    )
    semantic = next(row for row in base.records if row.stage == "hp2_references")
    second = replace(
        first,
        references=base.references,
        present_stages=frozenset({"hp2_references"}),
        records=(semantic, replace(record, key="hp2_references:1")),
        stage_statuses=(("hp2_references", "complete"),),
        artifacts=(ArtifactHandle("hp2_references", "href_semantic", "archive/fixture", "c" * 64),),
    )
    advance = Event()
    posted = Event()
    completed = Event()

    def operation(
        publish: Callable[[ParagraphSnapshot], None], out: MessageStream, err: MessageStream
    ) -> int:
        publish(
            ParagraphSnapshot(0, 1, first, context=InspectionContext("igr_citation_fixture", "."))
        )
        posted.set()
        assert advance.wait(5)
        publish(
            ParagraphSnapshot(
                0, 1, second, "complete", context=InspectionContext("igr_citation_fixture", ".")
            )
        )
        completed.set()
        return 0

    async def scenario() -> None:
        app = ReplayApp(operation, mode="ingestion", cancel=lambda: None)
        async with app.run_test(size=(100, 30)) as pilot:
            try:
                assert await asyncio.to_thread(posted.wait, 2)
                await pilot.pause()
                await pilot.press("n")
                assert app.selected_keys[0] == "hp2_references:0"
                assert 'Source: "[1]"' in content(app, "#inspector")
                assert "Record: drf_fixture_1" in content(app, "#inspector")
                advance.set()
                assert await asyncio.to_thread(completed.wait, 2)
                await pilot.pause()
                assert app.selected_keys[0] == "hp2_references:1"
                assert 'Source: "[1]"' in content(app, "#inspector")
                assert "Record: drf_fixture_1" in content(app, "#inspector")
                assert "Source authority ·" in content(app, "#inspector")
                assert "Archive evidence · href_semantic" not in content(app, "#inspector")
            finally:
                advance.set()

    asyncio.run(scenario())
