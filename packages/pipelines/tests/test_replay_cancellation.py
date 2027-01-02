"""Bounded real-process cancellation and durable interruption records."""

from __future__ import annotations

import hashlib
import io
import os
import re
import select
import shutil
import signal
import sqlite3
import subprocess
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from functools import partial
from multiprocessing import get_context
from multiprocessing.connection import Connection
from multiprocessing.synchronize import Event as ProcessGate
from pathlib import Path
from threading import Event, Thread
from time import monotonic
from typing import TextIO

import pytest
from kotekomi_adapters import LocalArchiveStore, SQLiteLedgerInitializer, sqlite_ledger_transaction
from kotekomi_adapters.extraction_view.tui import ReplayApp, StatusChanged
from kotekomi_adapters.ingestion_process import IngestionProcess, IngestionWorkerStopped, send_event
from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository
from kotekomi_application import StartIngestionRunInput, UtcIngestionRunClock, start_ingestion_run
from kotekomi_application.accepted_graph_base import (
    build_accepted_graph_base,
    pin_accepted_graph_base,
)
from kotekomi_application.committed_graph_delta import read_committed_graph_prefix
from kotekomi_application.hybrid_document_orchestration import (
    HybridStageId,
    IngestionParagraphCheckpoint,
    hybrid_paragraph_receipt_from_bytes,
)
from kotekomi_application.ingestion_execution import (
    AssignedIngestionRunIdFactory,
    CompositionFailure,
    FinishedEvent,
    IngestionProcessRequest,
    ParagraphEvent,
    StoppedExecutionInput,
    TextEvent,
)
from kotekomi_application.ingestion_inspection import (
    HybridParagraphProgress,
    HybridParagraphStageProgress,
    InspectionContext,
    ParagraphInput,
    ParagraphSnapshot,
)
from kotekomi_domain import (
    IngestionChangeSetOrigin,
    IngestionFailureCode,
    IngestionFailureStage,
    IngestionRunStatus,
)
from kotekomi_pipelines import ingestion_workflow
from kotekomi_pipelines.config import load_config
from kotekomi_pipelines.ingestion_run_inputs import load_ingestion_run_inputs
from kotekomi_pipelines.ingestion_workflow import finalize_stopped_ingestion, ingest_user_file
from kotekomi_pipelines.replay_reader.live import LiveIngestionInspection
from textual.pilot import Pilot

from packages.pipelines.tests.support.replay_fixtures import example_profile


def start_worker_run(request: IngestionProcessRequest) -> None:
    with sqlite_ledger_transaction(Path(request.ledger_path)) as ledger:
        base = pin_accepted_graph_base(
            ledger,
            LocalArchiveStore(
                load_config(
                    config_path=Path(request.config_path),
                    ledger_path_override=None,
                    archive_path_override=None,
                ).archive_path
            ),
        )
        start_ingestion_run(
            StartIngestionRunInput(request.source_path, "source.md", request.source_url, base),
            ledger,
            AssignedIngestionRunIdFactory(request.ingestion_run_id),
            UtcIngestionRunClock(),
        )


def blocked_worker(request: IngestionProcessRequest, connection: Connection) -> None:
    """Synthetic blocked runtime with one committed run and an open SQLite write."""
    if os.name == "posix":
        os.setsid()
    start_worker_run(request)
    with sqlite_ledger_transaction(Path(request.ledger_path)) as ledger:
        base = pin_accepted_graph_base(
            ledger,
            LocalArchiveStore(
                load_config(
                    config_path=Path(request.config_path),
                    ledger_path_override=None,
                    archive_path_override=None,
                ).archive_path
            ),
        )
        start_ingestion_run(
            StartIngestionRunInput(request.source_path, "source.md", request.source_url, base),
            ledger,
            AssignedIngestionRunIdFactory(request.ingestion_run_id + "_uncommitted"),
            UtcIngestionRunClock(),
        )
        if os.name == "posix":
            signal.signal(signal.SIGTERM, signal.SIG_IGN)  # Prove bounded escalation to SIGKILL.
        send_event(connection, TextEvent(text="blocked", is_error=False))
        Event().wait()


def pause_before_receipt_binding(
    reached: ProcessGate, request: IngestionProcessRequest, connection: Connection
) -> None:
    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    def before_binding(
        _ledger: SQLiteLedgerRepository,
        _checkpoint: IngestionParagraphCheckpoint,
        *,
        representation_id: str,
    ) -> None:
        reached.set()
        Event().wait()

    with pytest.MonkeyPatch.context() as pause:
        pause.setattr(SQLiteLedgerRepository, "save_ingestion_paragraph_checkpoint", before_binding)
        run_ingestion_worker(request, connection)


def worker_with_descendant(request: IngestionProcessRequest, connection: Connection) -> None:
    os.setsid()
    start_worker_run(request)
    marker = Path(request.ledger_path).parent / "descendant-pid"
    script = (
        "import signal,time\nsignal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "print('ready', flush=True)\ntime.sleep(30)\n"
    )
    child = subprocess.Popen([sys.executable, "-c", script], stdout=subprocess.PIPE, text=True)
    assert child.stdout is not None and child.stdout.readline().strip() == "ready"
    marker.write_text(str(child.pid))
    send_event(connection, TextEvent(text="blocked", is_error=False))
    Event().wait()


def snapshot_worker(request: IngestionProcessRequest, connection: Connection) -> None:
    send_event(connection, ParagraphEvent(snapshot=ParagraphSnapshot(0, 1, example_profile())))
    send_event(connection, TextEvent(text="fixture status", is_error=False))
    send_event(connection, FinishedEvent(code=7))
    connection.close()


def wrong_run_worker(request: IngestionProcessRequest, connection: Connection) -> None:
    snapshot = ParagraphSnapshot(
        0,
        1,
        example_profile(),
        context=InspectionContext(request.ingestion_run_id + "_different", "."),
    )
    send_event(connection, ParagraphEvent(snapshot=snapshot))
    connection.close()


def captured_composition_failure_worker(
    foreign_run_id: str | None, request: IngestionProcessRequest, connection: Connection
) -> None:
    err = io.StringIO()
    code = ingest_user_file(
        config_path=Path(request.config_path),
        source_file_path=Path(request.source_path),
        source_url=request.source_url,
        ingestion_run_id_factory=AssignedIngestionRunIdFactory(request.ingestion_run_id),
        stdout=io.StringIO(),
        stderr=err,
    )
    assert code == 0, err.getvalue()
    send_event(
        connection,
        FinishedEvent(
            code=0,
            composition_failure=CompositionFailure(
                ingestion_run_id=foreign_run_id or request.ingestion_run_id,
                diagnostic="fixture composition outage",
            ),
        ),
    )
    connection.close()


def terminal_failure_worker(request: IngestionProcessRequest, connection: Connection) -> None:
    start_worker_run(request)
    send_event(connection, TextEvent(text="Unexpected runtime failure", is_error=True))
    send_event(connection, FinishedEvent(code=1))
    connection.close()


def missing_terminal_worker(request: IngestionProcessRequest, connection: Connection) -> None:
    start_worker_run(request)
    connection.close()


def fatal_after_first_checkpoint_worker(
    request: IngestionProcessRequest, connection: Connection
) -> None:
    """Crash an actual ordinary ingestion after its first durable paragraph."""
    import resource

    from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

    os.setsid()
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))

    def fatal(progress: HybridParagraphProgress) -> None:
        assert progress.checkpoint.ordinal == 0
        os.kill(os.getpid(), signal.SIGSEGV)

    run_ingestion_workflow(
        config_path=Path(request.config_path),
        source_file_path=Path(request.source_path),
        source_url=request.source_url,
        stdout=io.StringIO(),
        stderr=io.StringIO(),
        ingestion_run_id_factory=AssignedIngestionRunIdFactory(request.ingestion_run_id),
        inspection_ledger_path=Path(request.ledger_path),
        paragraph_progress=fatal,
    )
    connection.close()


def fatal_worker_before_admission(request: IngestionProcessRequest, connection: Connection) -> None:
    del request, connection
    import resource

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    os.kill(os.getpid(), signal.SIGSEGV)


def fatal_worker_after_terminal(request: IngestionProcessRequest, connection: Connection) -> None:
    import faulthandler
    import resource

    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))
    # Exercise the ordinary owned worker even when the caller did not enable diagnostics.
    faulthandler.disable()
    run_ingestion_worker(request, connection)
    os.kill(os.getpid(), signal.SIGSEGV)


def stuck_worker_after_terminal(request: IngestionProcessRequest, connection: Connection) -> None:
    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    run_ingestion_worker(request, connection)
    # Real multiprocessing bootstrap must wait for this non-daemon thread.
    Thread(target=Event().wait).start()


def native_gil_worker_after_terminal(
    request: IngestionProcessRequest, connection: Connection
) -> None:
    import ctypes

    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    run_ingestion_worker(request, connection)
    # A genuine native sleep under the GIL prevents the Python watchdog.
    ctypes.PyDLL(None).sleep(10)


def slow_clean_worker_after_terminal(
    request: IngestionProcessRequest, connection: Connection
) -> None:
    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    run_ingestion_worker(request, connection)
    Thread(target=Event().wait, args=(1.35,)).start()


def worker_with_slow_docling_cleanup(
    request: IngestionProcessRequest, connection: Connection
) -> None:
    from kotekomi_adapters.docling_pdf_parser import (
        _DOCLING_WORKER_CLIENTS,  # pyright: ignore[reportPrivateUsage]
    )
    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    # Exercise the actual registered process client, without loading Docling or a model.
    # Its graceful subprocess exit exceeds the supervisor's post-terminal allowance.
    marker = Path(request.ledger_path).parent / "docling-cleanup-finished"
    child_code = (
        "import signal,sys,time; from pathlib import Path\n"
        "def finish(_signum, _frame):\n"
        "    signal.signal(signal.SIGTERM, signal.SIG_IGN)\n"
        "    time.sleep(3)\n"
        "    Path(sys.argv[1]).write_text('closed')\n"
        "    sys.exit(0)\n"
        "signal.signal(signal.SIGTERM,finish)\n"
        "print('ready',flush=True)\n"
        "while True: time.sleep(.1)\n"
    )
    child = subprocess.Popen(
        [sys.executable, "-c", child_code, str(marker)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
    )
    assert child.stdout is not None and child.stdout.readline() == b"ready\n"
    client = _DOCLING_WORKER_CLIENTS["embedded"]
    assert client._process is None  # pyright: ignore[reportPrivateUsage]
    client._process = child  # pyright: ignore[reportPrivateUsage]
    run_ingestion_worker(request, connection)


def worker_with_failed_docling_cleanup(
    request: IngestionProcessRequest, connection: Connection
) -> None:
    from kotekomi_pipelines import ingestion_worker

    def fail_cleanup() -> None:
        raise OSError("controlled close failure")

    ingestion_worker.close_docling_workers = fail_cleanup  # pyright: ignore[reportPrivateImportUsage]
    ingestion_worker.run_ingestion_worker(request, connection)


def _write_process_inputs(root: Path) -> Path:
    config = root / "kotekomi.toml"
    config.write_text(
        'ledger_path = "kotekomi.db"\n'
        'archive_path = "archive"\nruntime_profile = "fixture"\n'
        '[processing]\nrepresentation_policy_version = "deposited-source-v1"\n'
    )
    source = root / "source.md"
    source.write_text("# Source\n\nA coherent deposited fixture.\n")
    return root


@pytest.fixture
def fresh_process_root(tmp_path: Path) -> Path:
    return _write_process_inputs(tmp_path)


@pytest.fixture
def initialized_process_root(fresh_process_root: Path) -> Path:
    SQLiteLedgerInitializer(fresh_process_root / "kotekomi.db").initialize()
    return fresh_process_root


@pytest.fixture(scope="module")
def retained_process_seed(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = _write_process_inputs(tmp_path_factory.mktemp("retained-worker-state"))
    assert (
        ingest_user_file(
            config_path=root / "kotekomi.toml",
            source_file_path=root / "source.md",
            source_url="https://example.test/source",
            stdout=io.StringIO(),
            stderr=io.StringIO(),
        )
        == 0
    )
    return root


@pytest.fixture
def retained_process_root(fresh_process_root: Path, retained_process_seed: Path) -> Path:
    shutil.copy2(retained_process_seed / "kotekomi.db", fresh_process_root / "kotekomi.db")
    shutil.copytree(retained_process_seed / "archive", fresh_process_root / "archive")
    return fresh_process_root


def controller(
    root: Path,
    *,
    ledger_path: Path | None = None,
    source_path: Path | None = None,
    source_url: str = "https://example.test/source",
) -> IngestionProcess:
    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    ledger_path = ledger_path or (root / "kotekomi.db")

    def stopped(execution: StoppedExecutionInput) -> None:
        finalize_stopped_ingestion(Path(process.request.ledger_path), execution)

    process = IngestionProcess(
        config_path=str(root / "kotekomi.toml"),
        source_path=str(source_path or root / "source.md"),
        source_url=source_url,
        ledger_path=str(ledger_path),
        paragraph_ordinal=None,
        worker=run_ingestion_worker,
        on_stopped=stopped,
    )
    return process


@pytest.mark.parametrize("symlink", [False, True], ids=["relative-config", "symlink-request"])
def test_spawned_ingestion_finishes_with_assigned_run_identity(
    fresh_process_root: Path, symlink: bool
) -> None:
    ledger_path = fresh_process_root / "kotekomi.db"
    expected = ledger_path
    if symlink:
        alias_directory = fresh_process_root / "alias"
        alias_directory.mkdir()
        expected = alias_directory / "ledger-link.db"
        expected.symlink_to("../kotekomi.db")
    process = controller(fresh_process_root, ledger_path=expected)
    out, err = io.StringIO(), io.StringIO()
    assert process.run(lambda snapshot: None, out, err) == FinishedEvent(code=0)
    assert process.request.ingestion_run_id in out.getvalue()
    assert err.getvalue() == ""
    assert process.process is None
    assert process.request.ledger_path == str(ledger_path)
    with sqlite_ledger_transaction(ledger_path) as ledger:
        run = ledger.get_ingestion_run(process.request.ingestion_run_id)
        assert run is not None and run.status is IngestionRunStatus.CAPTURED
    assert (fresh_process_root / "archive").is_dir()
    if symlink:
        assert not (expected.parent / "archive").exists()


def test_worker_refuses_snapshot_from_another_run(fresh_process_root: Path) -> None:
    process = controller(fresh_process_root)
    process.worker = wrong_run_worker
    snapshots: list[ParagraphSnapshot] = []
    with pytest.raises(RuntimeError, match="snapshot belongs to another IngestionRun"):
        process.run(snapshots.append, io.StringIO(), io.StringIO())
    assert snapshots == []
    assert process.process is None
    assert not (fresh_process_root / "kotekomi.db").exists()


@pytest.mark.parametrize("foreign", [False, True], ids=["assigned-run", "other-captured-run"])
def test_terminal_composition_failure_is_bound_to_the_worker_run(
    retained_process_root: Path, foreign: bool
) -> None:
    root = retained_process_root
    ledger_path = root / "kotekomi.db"
    source = root / "new.md"
    source.write_text("# Another Source\n\nIndependent deposited evidence.\n")
    process = controller(root, source_path=source, source_url="https://example.test/new")
    run_id = process.request.ingestion_run_id
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (prior,) = ledger.list_ingestion_runs()
    assert prior.status is IngestionRunStatus.CAPTURED and prior.id != run_id
    process.worker = partial(captured_composition_failure_worker, prior.id if foreign else None)

    if foreign:
        with pytest.raises(
            RuntimeError, match="Composition failure belongs to another IngestionRun"
        ):
            process.run(lambda _: None, io.StringIO(), io.StringIO())
    else:
        result = process.run(lambda _: None, io.StringIO(), io.StringIO())
        assert result == FinishedEvent(
            code=0,
            composition_failure=CompositionFailure(
                ingestion_run_id=run_id, diagnostic="fixture composition outage"
            ),
        )

    assert process.process is None
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        assert ledger.get_ingestion_run(prior.id) == prior
        captured = ledger.get_ingestion_run(run_id)
        assert captured is not None and captured.status is IngestionRunStatus.CAPTURED


def test_worker_reads_stage_evidence_only_from_configured_archive(fresh_process_root: Path) -> None:
    root = fresh_process_root
    ledger_path = root / "kotekomi.db"
    archive_path = root / "configured-archive"
    config_path = root / "kotekomi.toml"
    config_path.write_text(
        config_path.read_text().replace(
            'archive_path = "archive"', 'archive_path = "configured-archive"'
        )
    )
    source = Path(__file__).parent / "fixtures" / "source_files" / "took-charge.pdf"
    process = controller(root, source_path=source)
    snapshots: list[ParagraphSnapshot] = []
    out, err = io.StringIO(), io.StringIO()

    assert process.run(snapshots.append, out, err) == FinishedEvent(code=0), err.getvalue()
    assert not err.getvalue()
    assert not (root / "archive").exists()
    run_id = process.request.ingestion_run_id
    (paragraph,) = load_ingestion_run_inputs(ledger_path, archive_path, ingestion_run_id=run_id)
    snapshot = snapshots[-1]
    assert snapshot.context is not None
    assert snapshot.context.ingestion_run_id == run_id
    assert snapshot.context.archive_root == str(archive_path)
    assert snapshot.profile.text == paragraph.text
    assert snapshot.profile.artifacts == paragraph.artifacts

    # Leave the exact evidence in the sibling Archive, with the configured copy missing.
    handle = next(a for a in paragraph.artifacts if a.stage == HybridStageId.HP1_MENTIONS.value)
    authoritative = archive_path / handle.path.removeprefix("archive/")
    legacy = root / handle.path
    legacy.parent.mkdir(parents=True)
    payload = authoritative.read_bytes()
    assert hashlib.sha256(payload).hexdigest() == handle.sha256
    legacy.write_bytes(payload)
    authoritative.unlink()
    config = load_config(
        config_path=config_path, ledger_path_override=None, archive_path_override=None
    )
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        run = ledger.get_ingestion_run(run_id)
    assert run is not None and run.status is IngestionRunStatus.CAPTURED
    inspection = LiveIngestionInspection(
        on_snapshot=snapshots.append, select_ordinal=None, stderr=err
    )
    presenter = inspection.prepare(config, run)
    with pytest.raises(FileNotFoundError) as missing:
        presenter.on_stage_progress(
            HybridParagraphStageProgress(
                paragraph.ordinal,
                1,
                paragraph.representation_id,
                paragraph.paragraph_node_id,
                HybridStageId.HP1_MENTIONS,
                paragraph.stage_outputs[handle.stage],
                False,
                stage_output_sha256=handle.sha256,
            )
        )
    assert missing.value.filename == str(authoritative)
    assert not err.getvalue()
    assert legacy.read_bytes() == payload


@pytest.mark.parametrize("existing_ledgers", [False, True], ids=["new", "existing"])
def test_worker_refuses_ledger_mismatch_before_writes(
    tmp_path: Path, existing_ledgers: bool
) -> None:
    from kotekomi_pipelines.ingestion_worker import run_ingestion_worker

    requested = tmp_path / "requested" / "kotekomi.db"
    configured = tmp_path / "configured" / "kotekomi.db"
    archive = configured.parent / "archive"
    config = tmp_path / "kotekomi.toml"
    config.write_text(
        'ledger_path = "configured/kotekomi.db"\narchive_path = "configured/archive"\n'
        'runtime_profile = "fixture"\n[processing]\n'
        'representation_policy_version = "deposited-source-v1"\n'
    )
    source = tmp_path / "source.txt"
    source.write_text("Synthetic deposited Source.\n")
    prior: dict[Path, bytes] = {}
    if existing_ledgers:
        for ledger_path in (requested, configured):
            SQLiteLedgerInitializer(ledger_path).initialize()
            prior[ledger_path] = ledger_path.read_bytes()
    stopped: list[StoppedExecutionInput] = []
    snapshots: list[ParagraphSnapshot] = []
    process = IngestionProcess(
        config_path=str(config),
        source_path=str(source),
        source_url="https://example.test/mismatched-ledger",
        ledger_path=str(requested),
        paragraph_ordinal=None,
        worker=run_ingestion_worker,
        on_stopped=stopped.append,
    )
    out, err = io.StringIO(), io.StringIO()
    result = process.run(snapshots.append, out, err)

    assert result == FinishedEvent(code=1, admission_refused=True)
    assert err.getvalue() == "Configured Ledger does not match the inspection Ledger.\n"
    assert out.getvalue() == "" and not snapshots and not stopped
    assert not archive.exists() and process.process is None
    if existing_ledgers:
        assert {path: path.read_bytes() for path in prior} == prior
    else:
        assert not requested.parent.exists() and not configured.parent.exists()


@pytest.mark.parametrize(
    ("reports_terminal", "rollback"),
    [(True, False), (False, False), (True, True)],
    ids=["error-status", "missing-status", "supervisor-clock-rollback"],
)
def test_unexpected_worker_failure_closes_its_running_ingestion_record(
    initialized_process_root: Path,
    reports_terminal: bool,
    rollback: bool,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    if rollback:
        # The worker uses its own ordinary UTC clock. The independently
        # started supervisor clock can regress behind that durable timestamp.
        from kotekomi_application.operation_clock import OperationClock

        earlier = datetime.now(UTC) - timedelta(seconds=1)
        monkeypatch.setattr(
            ingestion_workflow,
            "UtcIngestionRunClock",
            lambda: OperationClock(
                read_wall_time=lambda: earlier,
                read_monotonic=monotonic,
                on_rollback=lambda: None,
            ),
        )
    process = controller(initialized_process_root)
    process.worker = terminal_failure_worker if reports_terminal else missing_terminal_worker
    out, err = io.StringIO(), io.StringIO()
    if reports_terminal:
        assert process.run(lambda snapshot: None, out, err) == FinishedEvent(code=1)
        assert err.getvalue() == "Unexpected runtime failure\n"
    else:
        with pytest.raises(
            IngestionWorkerStopped, match="without a terminal result|closed unexpectedly"
        ) as stopped:
            process.run(lambda snapshot: None, out, err)
        assert stopped.value.worker_exit is not None
        assert stopped.value.worker_exit.code == 0
    assert process.process is None
    with sqlite_ledger_transaction(initialized_process_root / "kotekomi.db") as ledger:
        run = ledger.get_ingestion_run(process.request.ingestion_run_id)
        assert run is not None and run.status is IngestionRunStatus.ERROR
        assert run.failure_code is IngestionFailureCode.AUTOMATIC_EXTRACTION_FAILED
        assert run.completed_at is not None and run.completed_at >= run.started_at
        if rollback:
            assert run.completed_at == run.started_at
            assert "IngestionRun completion wall clock precedes durable start" in caplog.text
            assert run.safe_failure_message is not None
            assert "Observed worker exit code 0." in run.safe_failure_message


@pytest.mark.skipif(os.name != "posix", reason="Requires a native POSIX child signal.")
def test_fatal_worker_signal_preserves_committed_prefix_and_exact_exit(
    retained_process_root: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = retained_process_root
    source = Path(__file__).parent / "fixtures" / "source_files" / "took-charge.pdf"
    ledger_path = root / "kotekomi.db"
    archive = LocalArchiveStore(root / "archive")
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (prior,) = ledger.list_ingestion_runs()
        accepted = build_accepted_graph_base(ledger)
    monkeypatch.setattr(
        ingestion_workflow, "run_ingestion_worker", fatal_after_first_checkpoint_worker
    )
    err = io.StringIO()
    assert (
        ingestion_workflow.run_supervised_ingestion(
            config_path=root / "kotekomi.toml",
            source_file_path=source,
            source_url="https://example.test/fatal",
            stdout=io.StringIO(),
            stderr=err,
        )
        == 139
    )
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (run,) = tuple(item for item in ledger.list_ingestion_runs() if item.id != prior.id)
        assert run.status is IngestionRunStatus.ERROR
        assert run.ingestion_change_set_id is None
        assert run.safe_failure_message is not None
        assert "signal 11" in run.safe_failure_message and "-11" in run.safe_failure_message
        assert run.id in err.getvalue() and "signal 11" in err.getvalue()
        assert ledger.get_ingestion_run(prior.id) == prior
        assert build_accepted_graph_base(ledger) == accepted
        (checkpoint,) = ledger.list_ingestion_paragraph_checkpoints(run.id)
        prefix = read_committed_graph_prefix(run.id, ledger, archive)
        assert checkpoint.ordinal == 0
        assert prefix.delta_sha256s == (checkpoint.graph_delta_sha256,)


@pytest.mark.skipif(os.name != "posix", reason="Requires a native POSIX child signal.")
@pytest.mark.parametrize("source_missing", [False, True])
def test_ordinary_worker_closes_owned_docling_before_terminal(
    fresh_process_root: Path, monkeypatch: pytest.MonkeyPatch, source_missing: bool
) -> None:
    root = fresh_process_root
    source_path = root / ("missing.md" if source_missing else "source.md")
    monkeypatch.setattr(
        ingestion_workflow, "run_ingestion_worker", worker_with_slow_docling_cleanup
    )
    err = io.StringIO()
    assert ingestion_workflow.run_supervised_ingestion(
        config_path=root / "kotekomi.toml",
        source_file_path=source_path,
        source_url="https://example.test/source",
        stdout=io.StringIO(),
        stderr=err,
    ) == int(source_missing), err.getvalue()
    assert (root / "docling-cleanup-finished").read_text() == "closed"
    assert "signal" not in err.getvalue()
    with sqlite_ledger_transaction(root / "kotekomi.db", create=False) as ledger:
        (run,) = ledger.list_ingestion_runs()
        assert run.status is (
            IngestionRunStatus.ERROR if source_missing else IngestionRunStatus.CAPTURED
        )
        if source_missing:
            assert run.failure_code is IngestionFailureCode.FILE_NOT_FOUND
            assert run.safe_failure_message == "The requested deposited file was not found."
        else:
            assert run.safe_failure_message is None


def test_ordinary_worker_cleanup_error_is_not_hidden_by_capture(
    fresh_process_root: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    root = fresh_process_root
    monkeypatch.delenv("KOTEKOMI_POST_TERMINAL_MILESTONES", raising=False)
    monkeypatch.setattr(
        ingestion_workflow, "run_ingestion_worker", worker_with_failed_docling_cleanup
    )
    err = io.StringIO()
    assert (
        ingestion_workflow.run_supervised_ingestion(
            config_path=root / "kotekomi.toml",
            source_file_path=root / "source.md",
            source_url="https://example.test/source",
            stdout=io.StringIO(),
            stderr=err,
        )
        == 1
    )
    child_stderr = capfd.readouterr().err
    assert "Ingestion worker resource cleanup failed (OSError)." in child_stderr
    assert not terminal_milestones(child_stderr)
    assert "signal" not in err.getvalue()
    # This is a controlled cleanup failure, not a fabricated child signal.
    with sqlite_ledger_transaction(root / "kotekomi.db", create=False) as ledger:
        (run,) = ledger.list_ingestion_runs()
        assert run.status is IngestionRunStatus.CAPTURED
        assert run.safe_failure_message is None


_TERMINAL_MARKER = re.compile(r"INGESTION_TERMINAL ([1-9][0-9]*) ([0-9]+) ([a-z_]+)\n")
_TERMINAL_NAMES = frozenset(
    {
        "parent_diagnostic_invalid",
        "parent_diagnostic_os_error",
        "parent_diagnostic_poll_attempt",
        "parent_diagnostic_poll_empty",
        "parent_diagnostic_poll_ready",
        "parent_diagnostic_read_eof",
        "parent_diagnostic_read_other",
        "parent_diagnostic_read_sample",
        "parent_reaped",
        "parent_terminal_received",
        "parent_wait_entered",
        "worker_arm_attempt",
        "worker_callback_entered",
        "worker_finished_send_attempt",
        "worker_finished_send_returned",
        "worker_sample_error",
        "worker_sample_over_limit",
        "worker_sample_send_attempt",
        "worker_sample_send_returned",
        "worker_timer_start_attempt",
        "worker_timer_start_error",
        "worker_timer_started",
    }
)


def terminal_milestones(stderr: str) -> list[str]:
    """Recover complete fixed records even inside a concurrent diagnostic fragment."""
    names: list[str] = []
    for prefix in re.finditer("INGESTION_TERMINAL", stderr):
        record = _TERMINAL_MARKER.match(stderr, prefix.start())
        assert record is not None, f"Malformed terminal record at offset {prefix.start()}"
        name = record[3]
        assert name in _TERMINAL_NAMES, f"Unknown terminal record at offset {prefix.start()}"
        assert name not in names, f"Duplicate terminal record: {name}"
        names.append(name)
    return names


def assert_terminal_path(milestones: list[str], expected: list[str]) -> None:
    # Names are validated fixed metadata, never emit captured frame or source text.
    assert [name for name in milestones if name in expected] == expected, milestones


def test_terminal_milestones_retain_complete_record_after_fragmented_stderr() -> None:
    stderr = (
        "INGESTION_TERMINAL 123 100 parent_terminal_received\n"
        "Fatal Python error: Segmentation fault\n"
        "  File INGESTION_TERMINAL 123 101 parent_wait_entered\n"
        '"test_replay_cancellation.py", line 258 in fatal_worker_after_terminal\n'
        "INGESTION_TERMINAL 123 102 parent_reaped\n"
    )
    assert terminal_milestones(stderr) == [
        "parent_terminal_received",
        "parent_wait_entered",
        "parent_reaped",
    ]


@pytest.mark.parametrize(
    "record",
    [
        "INGESTION_TERMINAL 0 101 parent_wait_entered\n",
        "INGESTION_TERMINAL pid 101 parent_wait_entered\n",
        "INGESTION_TERMINAL 123 -1 parent_wait_entered\n",
        "INGESTION_TERMINAL 123 101 unrecognized_milestone\n",
        "INGESTION_TERMINAL 123 101 parent_wait_entered extra\n",
        "INGESTION_TERMINAL 123 101 parent_wait_entered",
        "INGESTION_TERMINAL",
    ],
)
def test_terminal_milestones_reject_malformed_embedded_record(record: str) -> None:
    with pytest.raises(AssertionError, match="(?:Malformed|Unknown) terminal record"):
        terminal_milestones("  File " + record)


def test_terminal_milestones_reject_duplicate_or_out_of_order_path() -> None:
    first = "INGESTION_TERMINAL 123 100 parent_terminal_received\n"
    middle = "INGESTION_TERMINAL 123 101 parent_wait_entered\n"
    last = "INGESTION_TERMINAL 123 102 parent_reaped\n"
    expected = ["parent_terminal_received", "parent_wait_entered", "parent_reaped"]
    with pytest.raises(AssertionError, match="Duplicate terminal record"):
        terminal_milestones(first + middle + middle + last)
    for stderr in (first + last + middle, first + last):
        with pytest.raises(AssertionError):
            assert_terminal_path(terminal_milestones(stderr), expected)


@pytest.mark.skipif(os.name != "posix", reason="Requires a native POSIX child signal.")
@pytest.mark.parametrize(
    ("worker", "admitted", "exit_code", "signal_number"),
    [
        (fatal_worker_before_admission, False, 139, 11),
        (fatal_worker_after_terminal, True, 139, 11),
        (stuck_worker_after_terminal, True, 143, 15),
        pytest.param(
            native_gil_worker_after_terminal,
            True,
            143,
            15,
            marks=pytest.mark.skipif(
                sys.platform != "linux", reason="Linux owned process wait state."
            ),
        ),
    ],
    ids=["before-admission", "after-terminal", "cleanup-after-terminal", "native-gil-wait"],
)
def test_ordinary_fatal_signal_respects_absent_or_terminal_run(
    fresh_process_root: Path,
    monkeypatch: pytest.MonkeyPatch,
    worker: Callable[[IngestionProcessRequest, Connection], None],
    admitted: bool,
    exit_code: int,
    signal_number: int,
    capfd: pytest.CaptureFixture[str],
) -> None:
    root = fresh_process_root
    monkeypatch.setenv("KOTEKOMI_POST_TERMINAL_MILESTONES", "1")
    monkeypatch.setattr(ingestion_workflow, "run_ingestion_worker", worker)
    err = io.StringIO()
    assert (
        ingestion_workflow.run_supervised_ingestion(
            config_path=root / "kotekomi.toml",
            source_file_path=root / "source.md",
            source_url="https://example.test/source",
            stdout=io.StringIO(),
            stderr=err,
        )
        == exit_code
    )
    assert f"signal {signal_number}" in err.getvalue()
    assert ("after supervisor cleanup" in err.getvalue()) == (
        worker in (stuck_worker_after_terminal, native_gil_worker_after_terminal)
    )
    child_stderr = capfd.readouterr().err
    milestones = terminal_milestones(child_stderr)
    if admitted:
        worker_path = [
            "worker_finished_send_attempt",
            "worker_finished_send_returned",
            "worker_arm_attempt",
            "worker_timer_start_attempt",
            "worker_timer_started",
        ]
        parent_path = ["parent_terminal_received", "parent_wait_entered", "parent_reaped"]
        assert_terminal_path(milestones, worker_path)
        assert_terminal_path(milestones, parent_path)
    else:
        assert not milestones
    if worker is fatal_worker_after_terminal:
        assert "Fatal Python error: Segmentation fault" in child_stderr
        assert "fatal_worker_after_terminal" in child_stderr
        assert "Fatal Python error" not in err.getvalue()
    if worker is stuck_worker_after_terminal:
        assert err.getvalue().count("Post-terminal worker diagnostic:") == 1
        assert "threading._shutdown" in err.getvalue()
        assert "threading.wait" in err.getvalue()
        assert "docling_cleanup_succeeded=true" in err.getvalue()
        assert "worker_callback_entered" in milestones
        assert "worker_sample_send_returned" in milestones
        assert "parent_diagnostic_read_sample" in milestones
        assert str(root) not in err.getvalue()
    else:
        assert "Post-terminal worker diagnostic:" not in err.getvalue()
    if worker is native_gil_worker_after_terminal:
        assert err.getvalue().count("Post-terminal worker OS wait state:") == 1
        assert "leader:S/" in err.getvalue()
        assert "worker_callback_entered" not in milestones
        assert "worker_sample_send_attempt" not in milestones
        assert "parent_diagnostic_read_eof" in milestones
        assert str(root) not in err.getvalue()
    else:
        assert "Post-terminal worker OS wait state:" not in err.getvalue()
    path = root / "kotekomi.db"
    if admitted:
        with sqlite_ledger_transaction(path, create=False) as ledger:
            (run,) = ledger.list_ingestion_runs()
            assert run.status is IngestionRunStatus.CAPTURED
            assert run.safe_failure_message is None
            assert run.id in err.getvalue()
    else:
        assert not path.exists() and not (root / "archive").exists()


def test_clean_slow_worker_shutdown_does_not_report_a_failure_diagnostic(
    fresh_process_root: Path, monkeypatch: pytest.MonkeyPatch, capfd: pytest.CaptureFixture[str]
) -> None:
    root = fresh_process_root
    monkeypatch.setenv("KOTEKOMI_POST_TERMINAL_MILESTONES", "1")
    monkeypatch.setattr(
        ingestion_workflow, "run_ingestion_worker", slow_clean_worker_after_terminal
    )
    err = io.StringIO()
    assert (
        ingestion_workflow.run_supervised_ingestion(
            config_path=root / "kotekomi.toml",
            source_file_path=root / "source.md",
            source_url="https://example.test/source",
            stdout=io.StringIO(),
            stderr=err,
        )
        == 0
    )
    assert err.getvalue() == ""
    milestones = terminal_milestones(capfd.readouterr().err)
    assert "worker_sample_send_returned" in milestones
    assert "parent_reaped" in milestones
    assert not any(name.startswith("parent_diagnostic_") for name in milestones)


@pytest.mark.skipif(os.name != "posix", reason="Requires a native POSIX child signal.")
@pytest.mark.parametrize("error_type", [OSError, ValueError])
def test_shutdown_diagnostic_stream_failure_cannot_replace_reaped_outcome(
    fresh_process_root: Path, error_type: type[OSError] | type[ValueError]
) -> None:
    process = controller(fresh_process_root)
    process.worker = stuck_worker_after_terminal
    stopped: list[StoppedExecutionInput] = []
    finalize = process.on_stopped

    def record(execution: StoppedExecutionInput) -> None:
        stopped.append(execution)
        finalize(execution)

    process.on_stopped = record

    class RejectDiagnostic(io.StringIO):
        def write(self, text: str) -> int:
            if text.startswith(
                ("Post-terminal worker diagnostic:", "Post-terminal worker OS wait state:")
            ):
                raise error_type("controlled diagnostic stream failure")
            return super().write(text)

    with pytest.raises(IngestionWorkerStopped) as failure:
        process.run(lambda snapshot: None, io.StringIO(), RejectDiagnostic())
    assert failure.value.worker_exit is not None
    assert failure.value.worker_exit.code == -15
    assert failure.value.worker_exit.cli_code == 143
    assert failure.value.worker_exit.supervisor_terminated
    assert len(stopped) == 1 and stopped[0].worker_exit == failure.value.worker_exit
    with sqlite_ledger_transaction(fresh_process_root / "kotekomi.db", create=False) as ledger:
        run = ledger.get_ingestion_run(process.request.ingestion_run_id)
        assert run is not None and run.status is IngestionRunStatus.CAPTURED
        assert run.safe_failure_message is None


@pytest.mark.skipif(sys.platform != "linux", reason="Requires Linux owned process wait state.")
def test_owned_worker_wait_state_refuses_foreign_unavailable_and_denied_process(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_adapters.ingestion_process import (
        _owned_child_wait_state,  # pyright: ignore[reportPrivateUsage]
    )

    child = subprocess.Popen(
        [sys.executable, "-c", "import time; print('ready',flush=True); time.sleep(10)"],
        stdout=subprocess.PIPE,
    )
    try:
        assert child.stdout is not None and child.stdout.readline() == b"ready\n"
        genuine = _owned_child_wait_state(child.pid)
        assert genuine is not None and "leader:" in genuine
        assert _owned_child_wait_state(os.getpid()) is None
        original = Path.read_text

        def denied(path: Path, encoding: str | None = None, errors: str | None = None) -> str:
            if path == Path("/proc") / str(child.pid) / "stat":
                raise PermissionError("controlled proc permission")
            return original(path, encoding=encoding, errors=errors)

        with monkeypatch.context() as patch:
            patch.setattr(Path, "read_text", denied)
            assert _owned_child_wait_state(child.pid) is None
    finally:
        child.terminate()
        child.wait(timeout=5)
    assert _owned_child_wait_state(child.pid) is None


def test_installed_cli_supervises_named_context_and_reuses_exact_receipts(
    fresh_process_root: Path,
) -> None:
    root = fresh_process_root
    source = Path(__file__).parent / "fixtures" / "source_files" / "took-charge.pdf"
    command = [
        str(Path(sys.executable).with_name("kotekomi")),
        "--config",
        str(root / "kotekomi.toml"),
        "ingest",
        str(source),
        "--url",
        "https://example.test/named",
        "--named-source-context",
    ]
    first = subprocess.run(command, capture_output=True, text=True, timeout=90, check=False)
    assert first.returncode == 0, first.stderr
    path = root / "kotekomi.db"
    with sqlite_ledger_transaction(path, create=False) as ledger:
        (run,) = ledger.list_ingestion_runs()
        assert run.id in first.stdout and run.status is IngestionRunStatus.CAPTURED
        old_tasks = tuple(x.id for x in ledger.list_extraction_tasks())
        old_models = tuple(x.id for x in ledger.list_model_runs())
        old_checkpoints = ledger.list_ingestion_paragraph_checkpoints(run.id)
        assert old_checkpoints
        archive = LocalArchiveStore(root / "archive")
        receipt = hybrid_paragraph_receipt_from_bytes(
            archive.read_hybrid_paragraph_receipt(old_checkpoints[0].receipt_id)
        )
        from kotekomi_application.hybrid_document_orchestration import (
            load_hybrid_pipeline_policy_manifest,
        )

        manifest = load_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id, archive)
        assert any(pin.identity == "named_source_context_v2" for pin in manifest.pins)
    second = subprocess.run(
        command,
        capture_output=True,
        text=True,
        timeout=90,
        check=False,
        env={**os.environ, "KOTEKOMI_POST_TERMINAL_MILESTONES": "1"},
    )
    assert second.returncode == 0, second.stderr
    assert "(reused)" in second.stdout
    assert not terminal_milestones(second.stderr)  # Pipe is not a private regular-file sink.
    with sqlite_ledger_transaction(path, create=False) as ledger:
        (retry,) = tuple(item for item in ledger.list_ingestion_runs() if item.id != run.id)
        assert retry.id in second.stdout and retry.status is IngestionRunStatus.CAPTURED
        assert tuple(x.id for x in ledger.list_extraction_tasks()) == old_tasks
        assert tuple(x.id for x in ledger.list_model_runs()) == old_models
        assert [
            (c.ordinal, c.receipt_id, c.receipt_sha256)
            for c in ledger.list_ingestion_paragraph_checkpoints(retry.id)
        ] == [(c.ordinal, c.receipt_id, c.receipt_sha256) for c in old_checkpoints]


@pytest.mark.skipif(os.name != "posix", reason="Requires a POSIX supervisor signal.")
@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM], ids=["ctrl-c", "sigterm"])
def test_ordinary_parent_signal_reaps_owned_worker_and_records_interruption(
    retained_process_root: Path,
    signum: signal.Signals,
) -> None:
    root = retained_process_root
    # Execute the real installed CLI dispatcher with an existing controlled
    # blocked worker. The signal is delivered to the supervisor, not its child.
    script = (
        "from kotekomi_pipelines import ingestion_workflow; "
        "from kotekomi_pipelines.cli import entrypoint; "
        "from packages.pipelines.tests.test_replay_cancellation import blocked_worker; "
        "ingestion_workflow.run_ingestion_worker = blocked_worker; entrypoint()"
    )
    command = [
        sys.executable,
        "-u",
        "-c",
        script,
        "--config",
        str(root / "kotekomi.toml"),
        "ingest",
        str(root / "source.md"),
        "--url",
        "https://example.test/signal",
    ]
    ledger_path = root / "kotekomi.db"
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (prior,) = ledger.list_ingestion_runs()
    proc = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        assert proc.stdout is not None
        assert select.select([proc.stdout], [], [], 15)[0], "Worker never reached the gate."
        assert proc.stdout.readline() == "blocked\n"
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            (active,) = tuple(item for item in ledger.list_ingestion_runs() if item.id != prior.id)
            assert active.status is IngestionRunStatus.RUNNING
        proc.send_signal(signum)
        _, error = proc.communicate(timeout=10)
        assert proc.returncode == 128 + signum, error
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            run = ledger.get_ingestion_run(active.id)
            assert run is not None and run.status is IngestionRunStatus.ERROR
            assert run.failure_code is IngestionFailureCode.USER_INTERRUPTED
            assert run.safe_failure_message is not None
            assert f"supervisor signal {int(signum)}" in run.safe_failure_message
            assert "worker exit code -9" in run.safe_failure_message
            assert ledger.get_ingestion_run(active.id + "_uncommitted") is None
            assert ledger.get_ingestion_run(prior.id) == prior
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGTERM)
            proc.wait(timeout=10)


@pytest.mark.parametrize("descendant", [False, True])
def test_cancellation_reaps_worker_preserves_evidence_and_records_interruption(
    retained_process_root: Path, descendant: bool
) -> None:
    if descendant and os.name != "posix":
        pytest.skip("POSIX process groups are required for this descendant assertion.")
    process = controller(retained_process_root)
    process.worker = worker_with_descendant if descendant else blocked_worker
    ledger_path = retained_process_root / "kotekomi.db"
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        (prior_run,) = ledger.list_ingestion_runs()
    assert prior_run.status is IngestionRunStatus.CAPTURED
    archived = {
        path: path.read_bytes()
        for path in (retained_process_root / "archive").rglob("*")
        if path.is_file()
    }
    assert archived
    ready = Event()
    results: list[FinishedEvent | int] = []
    failures: list[Exception] = []

    class Output(io.StringIO):
        def write(self, text: str) -> int:
            if text == "blocked\n":
                ready.set()
            return super().write(text)

    def run_controller() -> None:
        try:
            results.append(process.run(lambda snapshot: None, Output(), io.StringIO()))
        except Exception as error:
            failures.append(error)

    thread = Thread(target=run_controller)
    thread.start()
    try:
        assert ready.wait(5)
        with pytest.raises(ValueError, match="observed reaped worker exit"):
            finalize_stopped_ingestion(
                ledger_path, StoppedExecutionInput(process.request.ingestion_run_id, False)
            )
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            still_running = ledger.get_ingestion_run(process.request.ingestion_run_id)
            assert still_running is not None and still_running.status is IngestionRunStatus.RUNNING
        started = monotonic()
        process.cancel()
        thread.join(timeout=2)
        assert not thread.is_alive()
        assert monotonic() - started < 2
        assert failures == []
        assert results == [130]
        assert process.process is None
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            assert ledger.get_ingestion_run(prior_run.id) == prior_run
            run = ledger.get_ingestion_run(process.request.ingestion_run_id)
            assert run is not None and run.status is IngestionRunStatus.ERROR
            assert run.failure_stage is IngestionFailureStage.INTERRUPTION
            assert run.failure_code is IngestionFailureCode.USER_INTERRUPTED
            assert run.completed_at is not None
            assert (
                ledger.get_ingestion_run(process.request.ingestion_run_id + "_uncommitted") is None
            )
        assert all(path.read_bytes() == payload for path, payload in archived.items())
        if descendant:
            pid = (retained_process_root / "descendant-pid").read_text()
            state = subprocess.run(
                ["ps", "-o", "stat=", "-p", pid], capture_output=True, text=True, check=False
            ).stdout.strip()
            assert not state or state.startswith("Z")  # Stopped; its new parent owns reaping.
    finally:
        process.cancel()
        thread.join(timeout=2)


def test_cancel_between_receipt_publication_and_binding_reuses_only_on_retry(
    fresh_process_root: Path,
) -> None:
    root = fresh_process_root
    ledger_path = root / "kotekomi.db"
    archive = root / "archive"
    source = Path(__file__).parent / "fixtures" / "source_files" / "took-charge.pdf"
    reached = get_context("spawn").Event()
    process = controller(root, source_path=source)
    process.worker = partial(pause_before_receipt_binding, reached)
    run_id = process.request.ingestion_run_id

    def archive_hashes() -> dict[Path, str]:
        return {
            path.relative_to(archive): hashlib.sha256(path.read_bytes()).hexdigest()
            for path in archive.rglob("*")
            if path.is_file()
        }

    def replay(selected_run: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            (
                str(Path(sys.executable).with_name("kotekomi-live-replay")),
                "--plain",
                "--state-root",
                str(root),
                "--ingestion-run",
                selected_run,
                "--paragraph",
                "1",
            ),
            capture_output=True,
            text=True,
            timeout=15,
        )

    err = io.StringIO()
    with ThreadPoolExecutor(max_workers=1) as executor:
        result = executor.submit(process.run, lambda _snapshot: None, io.StringIO(), err)
        try:
            assert reached.wait(90), err.getvalue()
            assert process.process is not None and process.process.is_alive()
            (receipt_path,) = (archive / "extraction/paragraph-receipts").glob("*.json")
            receipt = hybrid_paragraph_receipt_from_bytes(receipt_path.read_bytes())
            early = archive_hashes()
            (staged_delta,) = (archive / "graph/committed-deltas").glob("*.json")

            store = LocalArchiveStore(archive)
            for stage in receipt.stages:
                if stage.output_id is not None:
                    path = store.ingestion_evidence_path(stage.stage_id.value, stage.output_id)
                    assert early[Path(path)] == stage.output_sha256
            assert not list((archive / "extraction/document-coverage").glob("*.json"))
            with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
                running = ledger.get_ingestion_run(run_id)
                assert running is not None and running.status is IngestionRunStatus.RUNNING
                assert (
                    ledger.get_ingestion_paragraph_checkpoint(
                        run_id, ordinal=0, paragraph_node_id=receipt.paragraph_node_id
                    )
                    is None
                )
                assert not read_committed_graph_prefix(run_id, ledger, store).deltas
                captures = ledger.list_source_captures()
                provenance = ledger.list_provenance_activities()
                tasks = ledger.list_extraction_tasks()
                model_runs = ledger.list_model_runs()

            before_read = ledger_path.read_bytes()
            refused = replay(run_id)
            assert refused.returncode == 1 and not refused.stdout
            assert "has no committed receipt for that paragraph" in refused.stderr
            assert archive_hashes() == early and ledger_path.read_bytes() == before_read
        finally:
            process.cancel()
        assert result.result(timeout=5) == 130, err.getvalue()

    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        stopped = ledger.get_ingestion_run(run_id)
        assert stopped is not None and stopped.status is IngestionRunStatus.ERROR
        assert stopped.failure_code is IngestionFailureCode.USER_INTERRUPTED
        assert stopped.ingestion_change_set_id is None
        assert not read_committed_graph_prefix(run_id, ledger, LocalArchiveStore(archive)).deltas

    assert archive_hashes() == early

    retried = subprocess.run(
        (
            str(Path(sys.executable).with_name("kotekomi")),
            "--config",
            process.request.config_path,
            "ingest",
            str(source),
            "--url",
            process.request.source_url,
        ),
        capture_output=True,
        text=True,
        timeout=90,
    )
    assert retried.returncode == 0, retried.stderr
    assert "Extraction paragraph 1/1: complete (reused)" in retried.stdout
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        retry, original = ledger.list_ingestion_runs()
        assert original == stopped
        assert retry.id != run_id and retry.status is IngestionRunStatus.CAPTURED
        assert retry.representation_id == receipt.representation_id
        assert retry.provenance_activity_id in {activity.id for activity in provenance}
        assert retry.ingestion_change_set_id is not None
        change_set = ledger.get_ingestion_change_set(retry.ingestion_change_set_id)
        assert (
            change_set is not None and change_set.analysis_origin is IngestionChangeSetOrigin.REUSED
        )
        assert ledger.list_source_captures() == captures
        assert ledger.list_extraction_tasks() == tasks and ledger.list_model_runs() == model_runs
        assert not ledger.list_assertions()
        retry_prefix = read_committed_graph_prefix(retry.id, ledger, LocalArchiveStore(archive))
        (retry_delta_sha,) = retry_prefix.delta_sha256s
        assert retry_prefix.deltas[0].identity.receipt_id == receipt.id
        assert retry_delta_sha != staged_delta.stem.removeprefix("pgd_")

        assert all(
            change.proposed_json.get("record_type") != "Assertion"
            for change in ledger.list_proposed_changes()
        )
    digest = early[receipt_path.relative_to(archive)]
    with sqlite3.connect(f"{ledger_path.as_uri()}?mode=ro", uri=True) as connection:
        assert connection.execute(
            "SELECT ingestion_run_id, ordinal, paragraph_node_id, receipt_id, receipt_sha256 "
            "FROM ingestion_paragraph_checkpoints"
        ).fetchall() == [(retry.id, 0, receipt.paragraph_node_id, receipt.id, digest)]
    early_directories = {path.parent for path in early}
    expected = dict(early)
    delta_path = Path("graph/committed-deltas") / f"pgd_{retry_delta_sha}.json"
    expected[delta_path] = retry_delta_sha
    assert {
        path: digest
        for path, digest in archive_hashes().items()
        if path.parent in early_directories
    } == expected


def test_cancel_before_process_start_creates_no_run(fresh_process_root: Path) -> None:
    process = controller(fresh_process_root)
    process.cancel()
    assert process.run(lambda snapshot: None, io.StringIO(), io.StringIO()) == 130
    assert not (fresh_process_root / "kotekomi.db").exists()
    assert not (fresh_process_root / "archive").exists()


@pytest.mark.parametrize("empty_ledger", [False, True], ids=["missing", "unmigrated"])
def test_stop_before_admission_preserves_uninitialized_storage(
    tmp_path: Path, empty_ledger: bool
) -> None:
    ledger = tmp_path / "kotekomi.db"
    if empty_ledger:
        sqlite3.connect(ledger).close()

    stopped = finalize_stopped_ingestion(ledger, StoppedExecutionInput("igr_not_started", True))

    assert stopped.disposition == "not_started"
    assert stopped.run is None
    assert ledger.exists() is empty_ledger
    if empty_ledger:
        assert ledger.read_bytes() == b""


def test_sync_tui_run_returns_to_caller_while_worker_was_blocked(
    initialized_process_root: Path,
) -> None:
    import asyncio

    process = controller(initialized_process_root)
    process.worker = blocked_worker
    ready = Event()
    quit_times: list[float] = []

    class AppWithProgress(ReplayApp):
        def on_status_changed(self, event: StatusChanged) -> None:
            super().on_status_changed(event)
            if event.text == "blocked":
                ready.set()

    app = AppWithProgress(process.run, mode="ingestion", cancel=process.cancel)

    async def quit_when_started(pilot: Pilot[object]) -> None:
        assert await asyncio.to_thread(ready.wait, 5)
        quit_times.append(monotonic())
        await pilot.press("q")

    try:
        assert app.run(headless=True, auto_pilot=quit_when_started) == 130
    finally:
        process.cancel()
    assert monotonic() - quit_times[0] < 2
    assert process.process is None
    with sqlite_ledger_transaction(initialized_process_root / "kotekomi.db") as ledger:
        run = ledger.get_ingestion_run(process.request.ingestion_run_id)
        assert run is not None and run.failure_code is IngestionFailureCode.USER_INTERRUPTED


def test_process_channel_roundtrips_typed_phase_snapshot_and_exit_code(
    fresh_process_root: Path,
) -> None:
    process = controller(fresh_process_root)
    process.worker = snapshot_worker
    snapshots: list[ParagraphSnapshot] = []
    out, err = io.StringIO(), io.StringIO()
    result = process.run(snapshots.append, out, err)
    assert result == FinishedEvent(code=7)
    assert snapshots == [ParagraphSnapshot(0, 1, example_profile())]
    assert out.getvalue() == "fixture status\n"
    assert err.getvalue() == ""


def test_replay_quit_interrupts_a_long_delay_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import asyncio

    from kotekomi_pipelines.replay_reader import live

    from packages.application.tests.test_hybrid_document_references import (
        _bundle,  # pyright: ignore[reportPrivateUsage]
        _parent_preview,  # pyright: ignore[reportPrivateUsage]
    )

    ready = Event()

    class DelayEvent(Event):
        def wait(self, timeout: float | None = None) -> bool:
            if timeout == 30:
                ready.set()
            return super().wait(timeout)

    bundle = _bundle(("Acme acted.",))
    preview = _parent_preview(bundle, paragraph_index=0, candidate_texts=("Acme",))
    paragraph = ParagraphInput(
        0,
        "Acme acted.",
        bundle.representation.id,
        preview.paragraph_node_id,
        0,
        "complete",
        (),
        {"hp1_mentions": preview},
        bundle,
    )
    quit_times: list[float] = []

    async def quit_during_delay(pilot: Pilot[object]) -> None:
        assert await asyncio.to_thread(ready.wait, 2)
        quit_times.append(monotonic())
        await pilot.press("q")

    original_run = ReplayApp.run

    def run(app: ReplayApp) -> int | None:
        return original_run(app, headless=True, auto_pilot=quit_during_delay)

    def is_interactive(stream: TextIO) -> bool:
        return True

    monkeypatch.setattr(live, "Event", DelayEvent)
    monkeypatch.setattr(live, "_is_interactive", is_interactive)
    monkeypatch.setattr(ReplayApp, "run", run)
    assert (
        live.replay_paragraphs(
            (paragraph,), None, plain=False, delay=30, ledger_path=Path("unused.db")
        )
        == 130
    )
    assert monotonic() - quit_times[0] < 2
