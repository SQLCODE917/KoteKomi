"""Archived stage evidence is usable before a live IngestionRun closes."""

from __future__ import annotations

import asyncio
import hashlib
import json
import multiprocessing
import os
import pty
import re
import select
import subprocess
import sys
import termios
from collections.abc import Generator
from contextlib import ExitStack, contextmanager
from dataclasses import replace
from datetime import timedelta
from functools import partial
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event as ProcessGate
from pathlib import Path
from threading import Event
from time import monotonic, monotonic_ns, time_ns

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.extraction_view.execution import IngestionProcess, send_event
from kotekomi_adapters.extraction_view.tui import (
    OperationFinished,
    ParagraphChanged,
    ReplayApp,
    SourcePane,
)
from kotekomi_application.hybrid_document_orchestration import (
    canonical_hybrid_paragraph_receipt_bytes,
    hybrid_paragraph_receipt_from_bytes,
)
from kotekomi_application.ingestion_debug_summary import DebugSummary
from kotekomi_application.ingestion_execution import (
    IngestionProcessRequest,
    ParagraphEvent,
    ProcessEvent,
)
from kotekomi_application.ingestion_runs import Uuid4IngestionRunIdFactory
from kotekomi_application.mention_proposer import (
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
)
from kotekomi_domain import IngestionRunStatus
from kotekomi_pipelines.hybrid_document_ingestion import (
    _FixtureMentionProposer,  # pyright: ignore[reportPrivateUsage]
)
from kotekomi_pipelines.ingestion_run_inputs import load_ingestion_run_inputs
from kotekomi_pipelines.replay_reader import ingestion_worker
from kotekomi_pipelines.replay_reader.live import finalize_stopped_ingestion
from rich.text import Text
from textual.widgets import Static

FIXTURES = Path(__file__).parent / "fixtures" / "source_files"
MENTIONS = "hp1_mentions"
REPLAY = str(Path(sys.executable).with_name("kotekomi-live-replay"))


@contextmanager
def _open_replay_terminal(
    state_root: Path, summary: Path
) -> Generator[tuple[int, subprocess.Popen[bytes]]]:
    terminal, slave = pty.openpty()
    try:
        try:
            termios.tcsetwinsize(slave, (45, 280))
            reader = subprocess.Popen(
                (REPLAY, "--state-root", str(state_root), "--witness-summary", str(summary)),
                stdin=slave,
                stdout=slave,
                stderr=slave,
                env={**os.environ, "TERM": "xterm-256color", "NO_COLOR": "1"},
            )
        finally:
            os.close(slave)
        try:
            yield terminal, reader
        finally:
            if reader.poll() is None:
                reader.kill()
                reader.wait(timeout=5)
    finally:
        os.close(terminal)


def _expect_terminal(terminal: int, *markers: str) -> None:
    end = monotonic() + 15
    output = bytearray()
    ansi = re.compile(rb"\x1b(?:\[[0-?]*[ -/]*[@-~]|\][^\x07]*\x07|[()][A-Za-z0-9])")
    while select.select([terminal], [], [], max(0, end - monotonic()))[0]:
        try:
            output.extend(os.read(terminal, 65536))
        except OSError:
            break
        display = ansi.sub(b"", output).decode(errors="replace")
        if all(marker in display for marker in markers):
            return
        if monotonic() >= end:
            break
    raise AssertionError(f"Expected terminal to show {markers!r}; read {output[-3000:]!r}")


def _browse_two_paragraphs(terminal: int, *witness: str) -> None:
    os.write(terminal, b"]")
    _expect_terminal(terminal, "Paragraph 2/3", "Caleb and Miriam made progress.")
    os.write(terminal, b"[")
    _expect_terminal(terminal, "Paragraph 1/3", *witness)


def _receipt_with_altered_diagnostics(payload: bytes) -> bytes:
    receipt = hybrid_paragraph_receipt_from_bytes(payload)
    changed = receipt.stages[0].model_copy(update={"diagnostics": ("altered after publication",)})
    return canonical_hybrid_paragraph_receipt_bytes(
        receipt.model_copy(update={"stages": (changed, *receipt.stages[1:])})
    )


async def _expect_receipt_refusal(
    terminal: int, path: Path, diagnostic: str, *, noncanonical: bool = False
) -> bytes:
    original = path.read_bytes()
    damaged = original + b"\n" if noncanonical else _receipt_with_altered_diagnostics(original)
    try:
        path.write_bytes(damaged)
        os.write(terminal, b"r")
        await asyncio.to_thread(
            _expect_terminal, terminal, "Saved evidence unavailable", diagnostic
        )
    finally:
        path.write_bytes(original)
    return original


def _pause_before_later_paragraphs(
    gates: tuple[tuple[ProcessGate, ProcessGate], ...],
    request: IngestionProcessRequest,
    connection: Connection,
) -> None:
    fixture_propose = _FixtureMentionProposer.propose
    first_evidence = Path(request.config_path).parent / "first-evidence-ns"

    def publish(channel: Connection, event: ProcessEvent) -> None:
        if isinstance(event, ParagraphEvent) and event.snapshot.ordinal == 0:
            if event.snapshot.profile.artifacts and not first_evidence.exists():
                first_evidence.write_text(str(monotonic_ns()))
        send_event(channel, event)
        if isinstance(event, ParagraphEvent):
            snapshot = event.snapshot
            if 0 < snapshot.ordinal <= len(gates) and not snapshot.profile.present_stages:
                paused, resume = gates[snapshot.ordinal - 1]
                paused.set()
                if not resume.wait(45):
                    raise TimeoutError(
                        f"The terminal test did not release paragraph {snapshot.ordinal + 1}."
                    )

    def propose_fixture_names(
        proposer: _FixtureMentionProposer, request: MentionProposalInput
    ) -> MentionProposalBatch:
        batch = fixture_propose(proposer, request)
        return replace(
            batch,
            proposals=tuple(
                MentionProposal(segment.label, name, 0, len(name), ("person",))
                for segment in request.source_segments
                for name in ("Miss Pross", "Caleb")
                if segment.exact_text.startswith(name)
            ),
        )

    with pytest.MonkeyPatch.context() as patch:
        patch.setattr(_FixtureMentionProposer, "propose", propose_fixture_names)
        patch.setattr(ingestion_worker, "send_event", publish)
        ingestion_worker.run_ingestion_worker(request, connection)


def test_live_source_opens_first_paragraph_evidence_while_second_is_paused(
    tmp_path: Path,
) -> None:
    first = FIXTURES / "took-charge.pdf"
    second = FIXTURES / "made-progress.pdf"
    third = FIXTURES / "led-the-way.pdf"
    assert hashlib.sha256(first.read_bytes()).hexdigest() == (
        "55e1953783e58e90f125968141146a9c445ccdcccc95831a3e657572c3578e25"
    )
    assert hashlib.sha256(second.read_bytes()).hexdigest() == (
        "26699168712406876db9055e747f068af4507d5c8087917d2bb388021fec256d"
    )
    assert hashlib.sha256(third.read_bytes()).hexdigest() == (
        "5d76d1098d504cd034cd0198f462520759436176c7b05d67943f9e0676a6fcd4"
    )
    source = tmp_path / "three-paragraphs.pdf"
    subprocess.run(
        (
            os.environ.get("KOTEKOMI_QPDF_EXECUTABLE", "qpdf"),
            "--deterministic-id",
            "--empty",
            "--pages",
            str(first),
            "1",
            str(second),
            "1",
            str(third),
            "1",
            "--",
            str(source),
        ),
        check=True,
        timeout=15,
    )
    ledger = tmp_path / "kotekomi.db"
    archive = tmp_path / "configured-archive"
    config = tmp_path / "kotekomi.toml"
    config.write_text(
        'ledger_path = "kotekomi.db"\narchive_path = "configured-archive"\n'
        'runtime_profile = "fixture"\n[processing]\n'
        'representation_policy_version = "deposited-source-v1"\n'
    )
    spawn = multiprocessing.get_context("spawn")
    paused, resume = spawn.Event(), spawn.Event()
    third_paused, resume_third = spawn.Event(), spawn.Event()
    second_visible, third_visible, completed = Event(), Event(), Event()

    class ObservedReplay(ReplayApp):
        def on_paragraph_changed(self, event: ParagraphChanged) -> None:
            super().on_paragraph_changed(event)
            if event.snapshot.ordinal == 1:
                second_visible.set()
            elif event.snapshot.ordinal == 2:
                third_visible.set()

        def on_operation_finished(self, event: OperationFinished) -> None:
            super().on_operation_finished(event)
            completed.set()

    def stopped(run_id: str, interrupted: bool) -> None:
        finalize_stopped_ingestion(ledger, run_id, interrupted)

    process = IngestionProcess(
        config_path=str(config),
        source_path=str(source),
        source_url="https://example.test/three-paragraphs",
        ledger_path=str(ledger),
        paragraph_ordinal=None,
        worker=partial(
            _pause_before_later_paragraphs, ((paused, resume), (third_paused, resume_third))
        ),
        on_stopped=stopped,
    )
    run_id = process.request.ingestion_run_id
    app = ObservedReplay(process.run, mode="ingestion", cancel=process.cancel)
    copied_summary = tmp_path / "copied-witness.json"
    copied_second_summary = tmp_path / "copied-second-witness.json"
    terminals = ExitStack()

    def reopen(*selection: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (
                REPLAY,
                "--plain",
                "--state-root",
                str(tmp_path),
                *selection,
            ),
            capture_output=True,
            text=True,
            timeout=15,
        )

    def inspector() -> str:
        value = app.query_one("#inspector", Static).content
        assert isinstance(value, Text)
        return value.plain

    async def drive() -> None:
        async with app.run_test(size=(160, 40)) as pilot:
            try:
                assert await asyncio.to_thread(paused.wait, 90)
                assert await asyncio.to_thread(second_visible.wait, 10)
                first = app.snapshots[0]
                second = app.snapshots[1]
                assert first.total == second.total == 3
                assert not second.profile.present_stages and not app.finished
                assert first.profile.text == "Miss Pross took charge."
                assert second.profile.text == "Caleb and Miriam made progress."
                assert first.context is not None and first.context.ingestion_run_id == run_id
                artifact = next(a for a in first.profile.artifacts if a.stage == MENTIONS)
                path = archive / artifact.path.removeprefix("archive/")
                assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact.sha256
                assert not tuple((archive / "extraction" / "document-coverage").glob("*.json"))
                with sqlite_ledger_transaction(ledger, create=False) as repository:
                    run = repository.get_ingestion_run(run_id)
                    assert run is not None and run.status is IngestionRunStatus.RUNNING
                    assert run.ingestion_change_set_id is None
                    assert repository.list_assertions() == ()
                    checkpoint = repository.get_ingestion_paragraph_checkpoint(
                        run_id, ordinal=0, paragraph_node_id=first.profile.paragraph_node_id
                    )
                    assert checkpoint is not None
                    other_id = Uuid4IngestionRunIdFactory().new_ingestion_run_id()
                    repository.create_ingestion_run(
                        run.model_copy(
                            update={
                                "id": other_id,
                                "started_at": run.started_at + timedelta(seconds=1),
                            }
                        )
                    )
                    assert repository.latest_ingestion_run_id() == other_id
                active_ledger_bytes = ledger.read_bytes()

                assert any(
                    r.stage == MENTIONS and r.spans[0].text == "Miss Pross"
                    for r in first.profile.records
                )
                assert app.current == 1
                app.on_source_pane_annotation_selected(
                    SourcePane.AnnotationSelected("hp1_mentions:0", first.profile.paragraph_node_id)
                )
                assert app.selected_keys.get(1) is None
                await pilot.press("left_square_bracket", "2", "3", "4", "5", "6", "7", "8")
                assert await pilot.click("#source", offset=(2, 0))
                early = inspector()
                selected = app.selected_keys[0]
                record = next(r for r in first.profile.records if r.key == selected)
                span = record.spans[0]
                assert record.stage == MENTIONS
                assert first.profile.text[span.start : span.end] == span.text
                assert f'\nSource: "{span.text}"\nRange: {span.start}:{span.end}\n' in early
                assert f"Archive evidence · {artifact.output_id}" in early
                assert f"IngestionRun: {run_id}" in early
                start = first.profile.node_start_char + span.start
                end = first.profile.node_start_char + span.end
                assert f"TextView: {first.profile.text_view_id} · {start}:{end}" in early
                assert f"SHA-256: {artifact.sha256}" in early
                assert not resume.is_set() and not app.finished
                verified_at = int((tmp_path / "first-evidence-ns").read_text())
                (tmp_path / "evidence-timing.txt").write_text(
                    f"verified_snapshot_to_click_ns={monotonic_ns() - verified_at}\n"
                    f"artifact_mtime_to_click_ns={time_ns() - path.stat().st_mtime_ns}\n"
                )
                await pilot.press("c")
                assert DebugSummary.model_validate_json(app.clipboard).selected_record_id == (
                    record.record_id
                )
                copied_summary.write_text(app.clipboard, encoding="utf-8")
                active_reopen = await asyncio.to_thread(
                    reopen, "--witness-summary", str(copied_summary)
                )
                assert active_reopen.returncode == 0, active_reopen.stderr
                assert (
                    "Saved paragraph only (Ledger recorded the Run as running)"
                    in active_reopen.stdout
                )
                assert f'Witness {record.record_id} · {span.start}:{span.end} "{span.text}"' in (
                    active_reopen.stdout
                )
                assert "paragraph 1/3 · complete" in active_reopen.stdout
                assert "paragraph 1/3 · replaying" not in active_reopen.stdout
                assert second.profile.text not in active_reopen.stdout
                terminal, reader = terminals.enter_context(
                    _open_replay_terminal(tmp_path, copied_summary)
                )
                witness = (
                    f'Source: "{span.text}"',
                    f"Range: {span.start}:{span.end}",
                    f"Archive evidence · {artifact.output_id}",
                    f"IngestionRun: {run_id}",
                    f"TextView: {first.profile.text_view_id} · {start}:{end}",
                    artifact.sha256,
                )
                await asyncio.to_thread(
                    _expect_terminal, terminal, "Saved paragraph only", *witness
                )

                by_number = await asyncio.to_thread(
                    reopen, "--ingestion-run", run_id, "--paragraph", "1", "--delay", "0.001"
                )
                assert by_number.returncode == 0, by_number.stderr
                assert (
                    "Saved paragraph only (Ledger recorded the Run as running)" in by_number.stdout
                )
                assert first.profile.text in by_number.stdout
                assert "paragraph 1/3 · replaying" in by_number.stdout

                for rejected_run, ordinal in ((other_id, "1"), (run_id, "2")):
                    refused = await asyncio.to_thread(
                        reopen, "--ingestion-run", rejected_run, "--paragraph", ordinal
                    )
                    assert refused.returncode == 1 and not refused.stdout
                    assert "has no committed receipt for that paragraph" in refused.stderr
                full = await asyncio.to_thread(reopen, "--ingestion-run", run_id)
                assert full.returncode == 1 and not full.stdout
                assert "has no completed Hybrid coverage report" in full.stderr

                receipt_path = (
                    archive / "extraction" / "paragraph-receipts" / f"{checkpoint.receipt_id}.json"
                )
                raw_receipt = await _expect_receipt_refusal(
                    terminal,
                    receipt_path,
                    "Paragraph receipt digest does not match the Run checkpoint",
                )
                assert hashlib.sha256(raw_receipt).hexdigest() == checkpoint.receipt_sha256
                receipt = hybrid_paragraph_receipt_from_bytes(raw_receipt)
                assert first.context.receipt_id == receipt.id
                assert first.context.policy_manifest_id == receipt.policy_manifest_id
                assert first.gap_reasons == receipt.gap_reasons
                assert dict(first.profile.stage_statuses) == {
                    stage.stage_id.value: stage.terminal_status or "not run"
                    for stage in receipt.stages
                }
                assert dict(first.profile.phase_diagnostics) == {
                    stage.stage_id.value: stage.diagnostics for stage in receipt.stages
                }
                os.write(terminal, b"c")
                await asyncio.to_thread(
                    _expect_terminal, terminal, "No verified paragraph is available to copy."
                )
                assert process.process is not None and process.process.is_alive()
                assert not app.finished and not resume.is_set()
                with sqlite_ledger_transaction(ledger, create=False) as repository:
                    assert len(repository.list_ingestion_runs()) == 2
                    assert repository.get_ingestion_run(run_id) == run
                    assert repository.list_assertions() == ()
                assert ledger.read_bytes() == active_ledger_bytes
                assert not tuple((archive / "extraction" / "document-coverage").glob("*.json"))

                resume.set()
                assert await asyncio.to_thread(third_paused.wait, 45)
                assert await asyncio.to_thread(third_visible.wait, 10)
                assert not resume_third.is_set() and not app.finished
                with sqlite_ledger_transaction(ledger, create=False) as repository:
                    assert repository.get_ingestion_run(run_id) == run
                    second_link = repository.get_ingestion_paragraph_checkpoint(
                        run_id, ordinal=1, paragraph_node_id=second.profile.paragraph_node_id
                    )
                    assert second_link is not None
                    repository.save_ingestion_paragraph_checkpoint(
                        replace(second_link, ingestion_run_id=other_id),
                        representation_id=second.profile.representation_id,
                    )
                active_ledger_bytes = ledger.read_bytes()
                os.write(terminal, b"r")
                await asyncio.to_thread(
                    _expect_terminal, terminal, "Ledger recorded the Run as running", *witness
                )
                await asyncio.to_thread(_browse_two_paragraphs, terminal, *witness)
                active_sibling = receipt_path.with_name(f"{second_link.receipt_id}.json")
                active_sibling_bytes = await _expect_receipt_refusal(
                    terminal,
                    active_sibling,
                    "Paragraph Receipt does not use canonical encoding",
                    noncanonical=True,
                )
                os.write(terminal, b"r")
                await asyncio.to_thread(
                    _expect_terminal, terminal, "Ledger recorded the Run as running", *witness
                )
                second_profile = app.snapshots[1].profile
                second_record = next(
                    item
                    for item in second_profile.records
                    if item.stage == MENTIONS and item.spans and item.spans[0].text == "Caleb"
                )
                mention_stage = hybrid_paragraph_receipt_from_bytes(active_sibling_bytes).stages[0]
                assert mention_stage.stage_id.value == MENTIONS
                second_witness = (
                    'Source: "Caleb"',
                    "Range: 0:5",
                    f"Record: {second_record.record_id}",
                    f"Archive evidence · {mention_stage.output_id}",
                    f"IngestionRun: {run_id}",
                    f"SHA-256: {mention_stage.output_sha256}",
                )
                await pilot.press("right_square_bracket", "n")
                assert app.current == 1 and app.selected_keys[1] == second_record.key
                assert all(line in inspector() for line in second_witness)
                await pilot.press("c")
                second_copy = DebugSummary.model_validate_json(app.clipboard)
                assert second_copy.selected_record_id == second_record.record_id
                assert second_copy.context is not None
                assert second_copy.context.receipt_id == second_link.receipt_id
                copied_second_summary.write_text(app.clipboard, encoding="utf-8")
                await pilot.press("left_square_bracket")
                assert app.current == 0 and app.selected_keys[0] == selected
                active_second = await asyncio.to_thread(
                    reopen, "--witness-summary", str(copied_second_summary)
                )
                assert active_second.returncode == 0, active_second.stderr
                assert f'Witness {second_record.record_id} · 0:5 "Caleb"' in active_second.stdout
                assert "paragraph 2/3 · complete" in active_second.stdout
                assert "paragraph 2/3 · replaying" not in active_second.stdout
                os.write(terminal, b"]")
                await asyncio.to_thread(_expect_terminal, terminal, "Paragraph 2/3")
                os.write(terminal, b"n")
                await asyncio.to_thread(_expect_terminal, terminal, *second_witness)
                unbound = await asyncio.to_thread(
                    reopen, "--ingestion-run", run_id, "--paragraph", "3"
                )
                assert unbound.returncode == 1 and not unbound.stdout
                assert "has no committed receipt for that paragraph" in unbound.stderr
                assert ledger.read_bytes() == active_ledger_bytes
                assert not tuple((archive / "extraction" / "document-coverage").glob("*.json"))
            finally:
                resume.set()
                resume_third.set()
            assert await asyncio.to_thread(completed.wait, 90)
            assert app.operation_code == 0
            assert app.current == 0 and app.selected_keys[0] == selected
            assert inspector() == early
            retained = load_ingestion_run_inputs(ledger, archive, ingestion_run_id=run_id)
            assert len(retained) == 3
            assert retained[0].text == first.profile.text and artifact in retained[0].artifacts
            settled_ledger_bytes = ledger.read_bytes()
            sibling_context = retained[1].context
            assert (
                sibling_context is not None and sibling_context.receipt_id == second_link.receipt_id
            )
            await _expect_receipt_refusal(
                terminal, active_sibling, "Paragraph receipt digest does not match coverage"
            )
            os.write(terminal, b"r")
            await asyncio.to_thread(
                _expect_terminal, terminal, "Run settled", "Paragraph 2/3", *second_witness
            )
            os.write(terminal, b"]")
            await asyncio.to_thread(
                _expect_terminal,
                terminal,
                "Paragraph 3/3",
                "Mrs. Reynolds and Mr. Darcy led the way.",
            )
            os.write(terminal, b"[")
            await asyncio.to_thread(_expect_terminal, terminal, "Paragraph 2/3", *second_witness)
            os.write(terminal, b"q")
            assert await asyncio.to_thread(reader.wait, 5) == 0
            with _open_replay_terminal(tmp_path, copied_second_summary) as (
                opened,
                reopened_reader,
            ):
                await asyncio.to_thread(
                    _expect_terminal, opened, "Replay of saved results complete", *second_witness
                )
                os.write(opened, b"[")
                await asyncio.to_thread(
                    _expect_terminal, opened, "Paragraph 1/3", first.profile.text
                )
                os.write(opened, b"]")
                await asyncio.to_thread(_expect_terminal, opened, "Paragraph 2/3", *second_witness)
                os.write(opened, b"q")
                assert await asyncio.to_thread(reopened_reader.wait, 5) == 0
            assert ledger.read_bytes() == settled_ledger_bytes
            await pilot.press("q")

    with terminals:
        try:
            asyncio.run(drive())
        finally:
            process.cancel()

    before = ledger.read_bytes()
    restored = DebugSummary.model_validate_json(copied_summary.read_bytes())
    reopened = reopen("--witness-summary", str(copied_summary))
    assert reopened.returncode == 0, reopened.stderr
    assert f'Witness {restored.selected_record_id} · 0:10 "Miss Pross"' in reopened.stdout
    assert "Miss Pross took charge." in reopened.stdout
    assert "Caleb and Miriam made progress." not in reopened.stdout

    wrong_run = reopen(
        "--witness-summary", str(copied_summary), "--ingestion-run", "igr_" + "0" * 32
    )
    assert wrong_run.returncode == 1 and not wrong_run.stdout
    assert "belongs to a different IngestionRun" in wrong_run.stderr

    shifted = json.loads(copied_summary.read_bytes())
    selection = next(
        r for r in shifted["records"][MENTIONS] if r["record_id"] == restored.selected_record_id
    )
    shifted["spans"][selection["spans"][0]] = [0, 4]
    wrong_range = tmp_path / "wrong-range.json"
    wrong_range.write_text(json.dumps(shifted), encoding="utf-8")
    unavailable = reopen("--witness-summary", str(wrong_range))
    assert unavailable.returncode == 1 and not unavailable.stdout
    assert "its exact TextView range is unavailable" in unavailable.stderr

    altered = json.loads(copied_summary.read_bytes())
    handle = next(item for item in altered["artifacts"] if item["stage"] == MENTIONS)
    handle["sha256"] = "0" * 64
    wrong_digest = tmp_path / "wrong-digest.json"
    wrong_digest.write_text(json.dumps(altered), encoding="utf-8")
    with _open_replay_terminal(tmp_path, wrong_digest) as (terminal, reader):
        _expect_terminal(
            terminal, "The copied witness does not match a completed stage in the receipt."
        )
        assert reader.wait(timeout=5) == 1
    assert ledger.read_bytes() == before
