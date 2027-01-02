"""Idempotent replay dispatch coverage for ``kotekomi-live-replay``.

Verifies that the CLI replays persisted annotations when ``--state-root``
already holds a completed run instead of erroring or re-running ingestion, and
that a fresh root still falls through to ingestion.
"""

from __future__ import annotations

import io
import shutil
import sqlite3
from datetime import timedelta
from pathlib import Path
from typing import TextIO

import pytest
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_pipelines.replay_reader.live import create_inspection_session, main
from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs


def test_help_exits_cleanly() -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--help"])
    assert excinfo.value.code == 0


def test_existing_root_without_state_is_not_replayable(tmp_path: Path) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--state-root", str(tmp_path)])
    assert "not replayable" in str(excinfo.value)


def test_missing_root_requires_ingest_args(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--state-root", str(tmp_path / "missing")])
    assert excinfo.value.code == 2
    assert "--config" in capsys.readouterr().err


def test_replay_stored_empty_paragraph_is_deterministic() -> None:
    stream = io.StringIO()
    presenter = create_inspection_session(Path("unused.db"), stream=stream)
    paragraph = ParagraphInput(
        ordinal=0,
        text="Hello world.",
        representation_id="rep_1",
        paragraph_node_id="node_1",
        node_start_char=0,
        status="complete",
        gap_reasons=(),
        stage_outputs={},
    )
    presenter.replay_stored((paragraph,), None)
    output = stream.getvalue()
    assert "Hello world." in output
    assert "paragraph 1/1" in output


@pytest.mark.parametrize("delay", ["-1", "nan", "inf"])
def test_invalid_delay_is_rejected(delay: str) -> None:
    with pytest.raises(SystemExit) as excinfo:
        main(["--delay", delay])
    assert excinfo.value.code == 2


def test_presentation_error_preserves_last_valid_annotations() -> None:
    from kotekomi_application.ingestion_inspection import ParagraphSnapshot

    from packages.application.tests.test_hybrid_document_references import (
        _bundle,  # pyright: ignore[reportPrivateUsage]
        _parent_preview,  # pyright: ignore[reportPrivateUsage]
    )

    text = "Acme acted."
    bundle = _bundle((text,))
    parent = _parent_preview(bundle, paragraph_index=0, candidate_texts=("Acme",))
    node = next(item for item in bundle.nodes if item.id == parent.paragraph_node_id)
    snapshots: list[ParagraphSnapshot] = []
    presenter = create_inspection_session(Path("unused.db"), on_snapshot=snapshots.append)
    paragraph = ParagraphInput(
        0,
        text,
        bundle.representation.id,
        node.id,
        node.start_char,
        "complete",
        (),
        {"hp1_mentions": parent, "hp3_grounding": object()},
        bundle,
    )
    presenter.replay_stored((paragraph,), None)
    assert presenter.presentation_failed
    assert (
        snapshots[-1].error
        == "Presentation error: hp3_grounding output is not a HybridEntityGroundingPreview."
    )
    assert snapshots[-1].profile.mentions[0].span.text == "Acme"
    assert snapshots[-1].profile.present_stages == frozenset({"hp1_mentions"})


@pytest.mark.parametrize(
    "interactive,plain,expected_tui",
    [(True, False, True), (True, True, False), (False, False, False)],
)
def test_both_stored_commands_share_output_selection(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    interactive: bool,
    plain: bool,
    expected_tui: bool,
) -> None:
    from kotekomi_adapters.extraction_view.tui import ReplayApp
    from kotekomi_pipelines.replay_reader import live, transport

    (tmp_path / "kotekomi.db").touch()
    (tmp_path / "archive").mkdir()
    paragraphs = (ParagraphInput(0, "Source text.", "rep_1", "node_1", 0, "complete", (), {}),)
    calls: list[ReplayApp] = []

    def load(
        ledger_path: Path, archive_path: Path, *, ingestion_run_id: str | None = None
    ) -> tuple[ParagraphInput, ...]:
        return paragraphs

    def run(app: ReplayApp) -> int:
        assert app.mode == "replay"
        calls.append(app)
        return 0

    def is_interactive(stream: TextIO) -> bool:
        return interactive

    monkeypatch.setattr(live, "_is_interactive", is_interactive)
    monkeypatch.setattr(live, "load_paragraph_inputs", load)
    monkeypatch.setattr(transport, "load_paragraph_inputs", load)
    monkeypatch.setattr(ReplayApp, "run", run)
    args = ["--state-root", str(tmp_path)] + (["--plain"] if plain else [])
    assert live.main(args) == transport.main(args) == 0
    assert len(calls) == (2 if expected_tui else 0)
    output = capsys.readouterr().out
    assert ("Source text." in output) == (not expected_tui)
    assert "\033" not in output


@pytest.fixture(scope="module")
def multiple_ingestion_capture(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """Two distinct, current-schema coverage reports in a real Ledger and Archive."""
    from kotekomi_pipelines.ingestion_workflow import ingest_user_file

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        write_fixture_ingestion_config,
    )

    root = tmp_path_factory.mktemp("multiple-ingestion")
    state = root / "state"
    config = write_fixture_ingestion_config(root)
    for name in ("first", "second"):
        source = root / f"{name}.md"
        source.write_text(f"# {name}\n\nAcme acted.\n")
        assert (
            ingest_user_file(
                config_path=config,
                source_file_path=source,
                source_url=f"https://example.test/{name}",
                stdout=io.StringIO(),
                stderr=io.StringIO(),
            )
            == 0
        )
    reports = tuple((state / "archive/extraction/document-coverage").glob("*.json"))
    assert len(reports) == 2
    return state


@pytest.fixture
def multiple_ingestion_root(tmp_path: Path, multiple_ingestion_capture: Path) -> Path:
    return shutil.copytree(multiple_ingestion_capture, tmp_path / "state")


def _saved_files(root: Path) -> dict[Path, bytes]:
    return {path.relative_to(root): path.read_bytes() for path in root.rglob("*") if path.is_file()}


@pytest.mark.parametrize("command", ["replay", "live-replay"])
def test_reopen_uses_the_selected_ledgers_archive_without_sibling_fallback(
    multiple_ingestion_root: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
    from kotekomi_pipelines.replay_reader import live, transport

    run = transport.main if command == "replay" else live.main
    root = multiple_ingestion_root
    ledger_path = root / "kotekomi.db"
    sibling = root / "archive"
    configured = root / "configured-archive"
    shutil.copytree(sibling, configured)
    config = root.parent / "reader.toml"
    content = (
        'ledger_path = "state/kotekomi.db"\narchive_path = "state/configured-archive"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )
    config.write_text(content)

    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        newest, older = ledger.list_ingestion_runs()
        assert newest.ingestion_change_set_id is not None
        change_set = ledger.get_ingestion_change_set(newest.ingestion_change_set_id)
        assert change_set is not None

    archive = LocalArchiveStore(configured)
    report_id = archive.find_hybrid_document_coverage_report_by_sha256(
        change_set.coverage_report_digest
    )
    assert report_id is not None
    report = configured / "extraction" / "document-coverage" / f"{report_id}.json"
    report.unlink()
    assert (sibling / report.relative_to(configured)).is_file()

    arguments = ["--state-root", str(root), "--plain"]
    # A launch configuration for another Ledger does not override the state root.
    foreign = root.parent / "foreign.toml"
    foreign.write_text(content.replace("state/kotekomi.db", "other/kotekomi.db"))
    before = _saved_files(root)
    assert run([*arguments, "--config", str(foreign)]) == 0
    assert run([*arguments, "--config", str(config), "--ingestion-run", older.id]) == 0

    def refuses_missing_report(args: list[str]) -> None:
        with pytest.raises(SystemExit) as failure:
            run(args)
        message = capsys.readouterr().err + str(failure.value)
        assert f"{newest.id}: coverage report is missing from the Archive" in message
        assert "Traceback" not in message

    refuses_missing_report([*arguments, "--config", str(config)])
    assert _saved_files(root) == before
    (root / "kotekomi.toml").write_text(content.replace('"state/', '"'))
    refuses_missing_report(arguments)


def test_replay_requires_only_the_selected_runs_coverage(
    multiple_ingestion_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction

    root = multiple_ingestion_root
    archive_path = root / "archive"
    archive = LocalArchiveStore(archive_path)
    reports: dict[str, Path] = {}
    with sqlite_ledger_transaction(root / "kotekomi.db", create=False) as ledger:
        newest, older = ledger.list_ingestion_runs()
        for run in (newest, older):
            assert run.ingestion_change_set_id is not None
            change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
            assert change_set is not None
            report_id = archive.find_hybrid_document_coverage_report_by_sha256(
                change_set.coverage_report_digest
            )
            assert report_id is not None
            reports[run.id] = archive_path / archive.ingestion_evidence_path(
                "HybridDocumentCoverageReport", report_id
            )

    default = ["--state-root", str(root), "--plain"]
    explicit = [*default, "--ingestion-run", older.id]
    for omitted, available, unavailable in (
        (newest, explicit, default),
        (older, default, explicit),
    ):
        report = reports[omitted.id]
        parked_report = report.rename(root.parent / report.name)
        try:
            before = _saved_files(root)
            assert main(available) == 0
            output = capsys.readouterr()
            assert output.err == ""
            selected, foreign = ("first", "second") if omitted == newest else ("second", "first")
            assert f"# {selected}" in output.out and f"# {foreign}" not in output.out
            assert "Acme acted." in output.out
            assert output.out.count("paragraph 1/2 · complete") == 1
            assert output.out.count("paragraph 2/2 · complete") == 1
            assert _saved_files(root) == before
            with pytest.raises(
                SystemExit,
                match=f"IngestionRun {omitted.id}: coverage report is missing from the Archive",
            ):
                main(unavailable)
            assert capsys.readouterr() == ("", "")
            assert _saved_files(root) == before
        finally:
            parked_report.rename(report)


@pytest.mark.parametrize(
    ("command", "swap_after_lookup"),
    [
        pytest.param("replay", False, id="replay"),
        pytest.param("live-replay", False, id="live-replay"),
        pytest.param("live-replay", True, id="coverage-swapped-after-lookup"),
    ],
)
def test_invalid_selected_evidence_is_a_clean_cli_error_without_older_fallback(
    multiple_ingestion_root: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    command: str,
    swap_after_lookup: bool,
) -> None:
    from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
    from kotekomi_pipelines.replay_reader import live, transport

    root = multiple_ingestion_root
    with sqlite_ledger_transaction(root / "kotekomi.db") as ledger:
        selected = ledger.list_ingestion_runs()[0]
        assert selected.ingestion_change_set_id is not None
        change_set = ledger.get_ingestion_change_set(selected.ingestion_change_set_id)
        assert change_set is not None
        report_id = LocalArchiveStore(
            root / "archive"
        ).find_hybrid_document_coverage_report_by_sha256(change_set.coverage_report_digest)
    report_path = root / f"archive/extraction/document-coverage/{report_id}.json"
    if swap_after_lookup:
        other_report = next(
            path for path in report_path.parent.glob("*.json") if path != report_path
        )

        def read(_archive: LocalArchiveStore, requested_id: str) -> bytes:
            assert requested_id == report_id
            return other_report.read_bytes()

        monkeypatch.setattr(LocalArchiveStore, "read_hybrid_document_coverage_report", read)
        diagnostic = "Coverage report digest mismatch"
    else:
        report_path.write_bytes(report_path.read_bytes() + b" ")
        diagnostic = "coverage report is missing"
    run = transport.main if command == "replay" else live.main
    with pytest.raises(SystemExit) as error:
        run(["--state-root", str(root), "--plain"])
    message = capsys.readouterr().err + str(error.value)
    assert "cannot replay" in message
    assert selected.id in message
    assert diagnostic in message
    assert "Traceback" not in message


def test_default_replay_leaves_unselected_history_unread(multiple_ingestion_root: Path) -> None:
    from kotekomi_adapters import sqlite_ledger_transaction

    ledger_path = multiple_ingestion_root / "kotekomi.db"
    with sqlite_ledger_transaction(ledger_path) as ledger:
        _, older = ledger.list_ingestion_runs()
    with sqlite3.connect(ledger_path) as database:
        database.execute("UPDATE ingestion_runs SET payload_json = ? WHERE id = ?", ("{", older.id))

    command = ["--state-root", str(multiple_ingestion_root), "--plain"]
    assert main(command) == 0
    with pytest.raises(SystemExit, match="Invalid JSON"):
        main([*command, "--ingestion-run", older.id])


@pytest.mark.parametrize("explicit", [False, True], ids=["default", "explicit"])
def test_replay_refuses_selected_run_with_another_rows_payload(
    multiple_ingestion_root: Path, explicit: bool
) -> None:
    from kotekomi_adapters import sqlite_ledger_transaction

    ledger_path = multiple_ingestion_root / "kotekomi.db"
    with sqlite_ledger_transaction(ledger_path) as ledger:
        selected, older = ledger.list_ingestion_runs()
    with sqlite3.connect(ledger_path) as database:
        database.execute(
            "UPDATE ingestion_runs SET payload_json = "
            "(SELECT payload_json FROM ingestion_runs WHERE id = ?) WHERE id = ?",
            (older.id, selected.id),
        )

    command = ["--state-root", str(multiple_ingestion_root), "--plain"]
    if explicit:
        command.extend(("--ingestion-run", selected.id))
    with pytest.raises(SystemExit, match=f"IngestionRun {selected.id}: Ledger row identity"):
        main(command)


def test_default_replay_refuses_latest_failed_run(multiple_ingestion_root: Path) -> None:
    from kotekomi_adapters import sqlite_ledger_transaction
    from kotekomi_domain import (
        IngestionFailureCode,
        IngestionFailureStage,
        IngestionRun,
        IngestionRunStatus,
    )

    with sqlite_ledger_transaction(multiple_ingestion_root / "kotekomi.db") as ledger:
        captured, _ = ledger.list_ingestion_runs()
        later = captured.started_at + timedelta(seconds=1)
        failed = IngestionRun(
            id="igr_latest_failure",
            requested_path="missing.pdf",
            display_filename="missing.pdf",
            requested_source_url="https://example.test/missing",
            status=IngestionRunStatus.ERROR,
            started_at=later,
            completed_at=later,
            failure_stage=IngestionFailureStage.SOURCE_VALIDATION,
            failure_code=IngestionFailureCode.FILE_NOT_FOUND,
            safe_failure_message="The requested deposited file was not found.",
        )
        ledger.create_ingestion_run(failed)

    command = ["--state-root", str(multiple_ingestion_root), "--plain"]
    with pytest.raises(
        SystemExit, match=f"IngestionRun {failed.id} .*no completed Hybrid coverage"
    ):
        main(command)
    assert main([*command, "--ingestion-run", captured.id]) == 0


@pytest.mark.parametrize("command", ["replay", "live-replay"])
def test_explicit_missing_run_is_a_clean_cli_error(
    multiple_ingestion_root: Path, capsys: pytest.CaptureFixture[str], command: str
) -> None:
    from kotekomi_pipelines.replay_reader import live, transport

    run = transport.main if command == "replay" else live.main
    with pytest.raises(SystemExit) as error:
        run(
            [
                "--state-root",
                str(multiple_ingestion_root),
                "--ingestion-run",
                "igr_missing",
                "--plain",
            ]
        )
    message = capsys.readouterr().err + str(error.value)
    assert "IngestionRun not found: igr_missing" in message
    assert "Traceback" not in message


def test_ingestion_run_selection_requires_existing_state(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as error:
        main(["--state-root", str(tmp_path / "missing"), "--ingestion-run", "igr_selected"])
    assert error.value.code == 2
    assert "--ingestion-run requires an existing --state-root" in capsys.readouterr().err


def test_injected_ingestion_streams_keep_failure_output_off_global_stdout(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    from kotekomi_pipelines.ingestion_workflow import ingest_user_file

    config = tmp_path / "kotekomi.toml"
    config.write_text(
        f'ledger_path = "{tmp_path}/state.db"\n'
        f'archive_path = "{tmp_path}/archive"\nruntime_profile = "fixture"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )
    out, err = io.StringIO(), io.StringIO()
    code = ingest_user_file(
        config_path=config,
        source_file_path=tmp_path / "missing.txt",
        source_url="https://example.test/source",
        stdout=out,
        stderr=err,
    )
    assert code == 1
    assert out.getvalue().startswith("Ingestion run: igr_")
    assert "not found" in err.getvalue()
    assert capsys.readouterr() == ("", "")


def test_fresh_tui_keeps_mode_when_textual_captures_stdout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from collections.abc import Callable
    from contextlib import redirect_stdout

    from kotekomi_adapters.extraction_view.tui import MessageStream, ReplayApp, StatusChanged
    from kotekomi_adapters.ingestion_process import IngestionProcess
    from kotekomi_application.ingestion_execution import FinishedEvent
    from kotekomi_application.ingestion_inspection import ParagraphSnapshot
    from kotekomi_pipelines.replay_reader import live
    from textual.message import Message

    from packages.pipelines.tests.support.replay_fixtures import example_profile

    snapshot = ParagraphSnapshot(0, 1, example_profile(), "complete")
    snapshots: list[ParagraphSnapshot] = []
    messages: list[Message] = []

    def is_interactive(stream: TextIO) -> bool:
        return not isinstance(stream, io.StringIO)

    def run_process(
        _process: IngestionProcess,
        publish: Callable[[ParagraphSnapshot], None],
        out: TextIO,
        _err: TextIO,
    ) -> FinishedEvent:
        out.write("Ingestion run: igr_fixture\n")
        publish(snapshot)
        return FinishedEvent(code=0)

    def post(message: Message) -> bool:
        messages.append(message)
        return True

    def run(app: ReplayApp) -> int:
        assert app.mode == "ingestion"
        with redirect_stdout(io.StringIO()):
            result = app.operation(
                snapshots.append, MessageStream(post), MessageStream(post, is_error=True)
            )
        assert isinstance(result, FinishedEvent)
        return result.code

    monkeypatch.setattr(live, "_is_interactive", is_interactive)
    monkeypatch.setattr(IngestionProcess, "run", run_process)
    monkeypatch.setattr(ReplayApp, "run", run)
    config = tmp_path / "source.toml"
    config.write_text(
        f'ledger_path = "{tmp_path}/original.db"\n'
        f'archive_path = "{tmp_path}/original-archive"\n'
        'runtime_profile = "fixture"\n'
    )
    assert (
        live.main(
            [
                "--config",
                str(config),
                "--source",
                str(tmp_path / "source.md"),
                "--url",
                "https://example.test/source",
                "--state-root",
                str(tmp_path / "new-state"),
            ]
        )
        == 0
    )
    assert snapshots == [snapshot]
    assert [message.text for message in messages if isinstance(message, StatusChanged)] == [
        "Ingestion run: igr_fixture"
    ]


@pytest.fixture(scope="module")
def paragraph_cli_capture(tmp_path_factory: pytest.TempPathFactory) -> tuple[Path, ParagraphInput]:
    from kotekomi_pipelines.ingestion_workflow import ingest_user_file

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        write_fixture_ingestion_config,
    )

    root = tmp_path_factory.mktemp("paragraph-cli")
    source = Path(__file__).parent / "fixtures/source_files/took-charge.pdf"
    errors = io.StringIO()
    assert (
        ingest_user_file(
            config_path=write_fixture_ingestion_config(root),
            source_file_path=source,
            source_url="https://example.test/took-charge",
            stdout=io.StringIO(),
            stderr=errors,
        )
        == 0
    ), errors.getvalue()
    state = root / "state"
    (paragraph,) = load_paragraph_inputs(state / "kotekomi.db", state / "archive")
    return state, paragraph


@pytest.fixture(params=["archive", "separate-archive"], ids=["default-archive", "custom-archive"])
def paragraph_cli_config(tmp_path: Path, request: pytest.FixtureRequest) -> tuple[Path, str | None]:
    from typing import cast

    directory = cast(str, request.param)
    config = tmp_path / "kotekomi.toml"
    config.write_text(
        f'ledger_path = "state/kotekomi.db"\narchive_path = "state/{directory}"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )
    archive_root = None if directory == "archive" else str(tmp_path / "state" / directory)
    return config, archive_root


def test_paragraph_cli_returns_compact_summary_and_typed_phase(
    paragraph_cli_capture: tuple[Path, ParagraphInput],
    paragraph_cli_config: tuple[Path, str | None],
    capsys: pytest.CaptureFixture[str],
) -> None:
    import json

    from kotekomi_application.ingestion_debug_summary import DebugSummary
    from kotekomi_pipelines.cli import main as cli_main

    seed, paragraph = paragraph_cli_capture
    assert paragraph.context
    config, archive_root = paragraph_cli_config
    root = shutil.copytree(seed, config.parent / "state")
    if archive_root is not None:
        (root / "archive").rename(archive_root)
    before = _saved_files(config.parent)
    arguments = [
        "--config",
        str(config),
        "ingestions",
        "paragraph",
        paragraph.context.ingestion_run_id,
        "--node",
        paragraph.paragraph_node_id,
        "--format",
        "json",
    ]
    assert cli_main(arguments) == 0
    output = capsys.readouterr()
    summary = DebugSummary.model_validate_json(output.out)
    assert summary.source.text == paragraph.text == "Miss Pross took charge."
    assert summary.context is not None
    assert summary.context.ingestion_run_id == paragraph.context.ingestion_run_id
    assert summary.context.state_root == str(root)
    assert summary.context.receipt_id == paragraph.context.receipt_id
    assert json.loads(output.out)["context"].get("archive_root") == archive_root
    assert summary.artifacts == paragraph.artifacts
    assert output.err == ""
    assert cli_main(arguments + ["--phase", "hp1_mentions"]) == 0
    phase = json.loads(capsys.readouterr().out)
    assert phase["binding"] == "receipt"
    assert phase["evidence"]["id"] == next(
        a.output_id for a in paragraph.artifacts if a.stage == "hp1_mentions"
    )
    assert cli_main(arguments + ["--phase", "hp1_mentions", "--record-id", "missing"]) == 1
    output = capsys.readouterr()
    assert output.out == "" and "does not belong" in output.err
    assert _saved_files(config.parent) == before

    if archive_root is None:
        (root / "kotekomi.db").rename(root / "saved.db")
        unavailable = "unable to open database file"
    else:
        Path(archive_root).rename(root / "archive")
        unavailable = "coverage report is missing from the Archive"
    before = _saved_files(config.parent)
    assert cli_main(arguments) == 1
    output = capsys.readouterr()
    assert _saved_files(config.parent) == before
    assert output.out == "" and unavailable in output.err


def test_paragraph_cli_rejects_unscoped_selector_cleanly(
    paragraph_cli_config: tuple[Path, str | None], capsys: pytest.CaptureFixture[str]
) -> None:
    from kotekomi_pipelines.cli import main as cli_main

    config, _ = paragraph_cli_config
    before = _saved_files(config.parent)
    assert (
        cli_main(
            [
                "--config",
                str(config),
                "ingestions",
                "paragraph",
                "igr_missing",
                "--node",
                "nod_missing",
                "--trace-id",
                "missing",
            ]
        )
        == 1
    )
    output = capsys.readouterr()
    assert output.out == "" and "require --phase" in output.err
    assert _saved_files(config.parent) == before
