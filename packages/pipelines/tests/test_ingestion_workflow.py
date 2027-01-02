"""ISC-01: every fresh-ingestion interface persists the same composition outcomes.

The deterministic fixtures supply analyzer and model output only.
Ingestion, composition, persistence, and replay run through production code.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import ast
import hashlib
import io
import json
import os
import shutil
from multiprocessing.connection import Connection
from pathlib import Path
from typing import Any, cast

import pytest
from kotekomi_adapters import sqlite_ledger_transaction
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_adapters.extraction_view.render import render_live_block
from kotekomi_adapters.ingestion_process import send_event
from kotekomi_application import (
    EventCompositionRecord,
    EventCompositionStatus,
)
from kotekomi_application.ingestion_execution import (
    CompositionFailure,
    FinishedEvent,
    IngestionProcessRequest,
    ParagraphEvent,
    ProcessEvent,
)
from kotekomi_application.ingestion_inspection import ParagraphSnapshot
from kotekomi_domain import IngestionRunStatus
from kotekomi_pipelines import cli, ingestion_worker, ingestion_workflow
from kotekomi_pipelines.ingestion_worker import run_ingestion_worker
from kotekomi_pipelines.replay_reader import live, transport
from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    install_ingestion_analysis_fixtures,
    write_fixture_ingestion_config,
)

SOURCE_URL = "https://example.test/pdf"


def test_ingestion_workflow_does_not_import_cli() -> None:
    workflow = Path(__file__).resolve().parents[1] / "src/kotekomi_pipelines/ingestion_workflow.py"
    cli_imports: list[int] = []
    for node in ast.walk(ast.parse(workflow.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            if any(alias.name == "kotekomi_pipelines.cli" for alias in node.names):
                cli_imports.append(node.lineno)
        elif isinstance(node, ast.ImportFrom):
            module = node.module or ""
            if node.level == 1:
                module = ".".join(part for part in ("kotekomi_pipelines", module) if part)
            if module == "kotekomi_pipelines.cli" or (
                module == "kotekomi_pipelines" and any(alias.name == "cli" for alias in node.names)
            ):
                cli_imports.append(node.lineno)
    assert not cli_imports, f"{workflow.name} imports the CLI at lines {cli_imports}"


def test_ingestion_literal_object_selection_has_one_live_and_cold_owner() -> None:
    packages = Path(__file__).resolve().parents[2]
    application = packages / "application/src/kotekomi_application"
    pipeline = packages / "pipelines/src/kotekomi_pipelines/hybrid_document_ingestion.py"
    decision = "_literal_object_selected"
    owners = [
        path
        for path in application.rglob("*.py")
        if f"def {decision}(" in path.read_text(encoding="utf-8")
    ]
    assert owners == [application / "hybrid_event_semantics_preview.py"]

    def calls(path: Path, owner: str, callee: str) -> bool:
        functions = ast.parse(path.read_text(encoding="utf-8")).body
        function = next(
            node for node in functions if isinstance(node, ast.FunctionDef) and node.name == owner
        )
        return any(
            isinstance(node, ast.Call)
            and isinstance(node.func, ast.Name)
            and node.func.id == callee
            for node in ast.walk(function)
        )

    assert calls(pipeline, "run_hybrid_paragraph_composition", "run_hybrid_event_semantics_preview")
    assert calls(owners[0], "run_hybrid_event_semantics_preview", decision)
    assert calls(
        owners[0], "load_hybrid_event_semantics_with_trigger", "_verify_literal_object_selection"
    )
    assert calls(owners[0], "_verify_literal_object_selection", decision)
    time_decision = "_source_bound_time_is_fixed"
    assert [
        path
        for path in application.rglob("*.py")
        if f"def {time_decision}(" in path.read_text(encoding="utf-8")
    ] == owners
    assert calls(owners[0], "_literal_presentation_input", time_decision)
    assert calls(owners[0], "_literal_presentation_supported", time_decision)
    assert calls(owners[0], "run_hybrid_event_semantics_preview", "_literal_presentation_supported")
    assert calls(owners[0], "_verify_literal_presentation", "_literal_presentation_supported")


class _ChosenAnalyzer(ChosenAnalyzer):
    producer_id = "isc01-analyzer"
    model_id = "isc01-analyzer-model"
    resource_identity = "e" * 64


def _install_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    install_ingestion_analysis_fixtures(monkeypatch, analyzer=_ChosenAnalyzer())


def _raise_composition_outage(**_arguments: object) -> Any:
    raise RuntimeError("fixture composition outage")


class _RecordingConnection:
    """Transport stand-in that records the worker's event frames."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []

    def send_bytes(self, payload: bytes) -> None:
        self.frames.append(payload)

    def close(self) -> None:
        return None

    def code(self) -> int:
        for frame in self.frames:
            payload = json.loads(frame)
            if payload["kind"] == "finished":
                return int(payload["code"])
        raise AssertionError("the worker reported no terminal frame")

    def text_events(self) -> list[tuple[str, bool]]:
        from kotekomi_adapters.ingestion_process import _EVENT_ADAPTER
        from kotekomi_application.ingestion_execution import TextEvent

        return [
            (event.text, event.is_error)
            for event in map(_EVENT_ADAPTER.validate_json, self.frames)
            if isinstance(event, TextEvent)
        ]

    def error_text(self) -> str:
        return "\n".join(text for text, is_error in self.text_events() if is_error)

    def snapshots(self) -> list[ParagraphSnapshot]:
        from kotekomi_adapters.ingestion_process import _EVENT_ADAPTER
        from kotekomi_application.ingestion_execution import ParagraphEvent

        snapshots: list[ParagraphSnapshot] = []
        for frame in self.frames:
            event = _EVENT_ADAPTER.validate_json(frame)
            if isinstance(event, ParagraphEvent):
                snapshots.append(event.snapshot)
        return snapshots


def _run_cli(root: Path) -> int:
    return cli.main(
        [
            "--config",
            str(write_fixture_ingestion_config(root)),
            "ingest",
            str(PDF_FIXTURE),
            "--url",
            SOURCE_URL,
        ]
    )


def _run_plain_live(root: Path) -> int:
    return live.main(
        [
            "--config",
            str(write_fixture_ingestion_config(root)),
            "--source",
            str(PDF_FIXTURE),
            "--url",
            SOURCE_URL,
            "--state-root",
            str(root / "state"),
            "--plain",
        ]
    )


def _run_worker(
    root: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    run_id: str = "igr_isc01_worker",
) -> _RecordingConnection:
    state = root / "state"
    # Session setup belongs to the spawned worker; in-process it is a no-op shim.
    monkeypatch.setattr(os, "setsid", lambda: None)
    connection = _RecordingConnection()
    run_ingestion_worker(
        IngestionProcessRequest(
            config_path=str(write_fixture_ingestion_config(root)),
            source_path=str(PDF_FIXTURE),
            source_url=SOURCE_URL,
            ledger_path=str(state / "kotekomi.db"),
            ingestion_run_id=run_id,
            paragraph_ordinal=None,
        ),
        cast("Any", connection),
    )
    return connection


def _composition_outcomes(
    root: Path,
) -> list[tuple[str, str | None, str | None, str | None, str | None]]:
    """Return Event composition semantics without assigned IDs or timestamps."""
    outcomes_dir = root / "state" / "composition-outcomes"
    if not outcomes_dir.exists():
        return []
    outcomes = [
        (
            record.status.value,
            record.hold_reason,
            record.relation_label,
            record.subject_text,
            record.object_text,
        )
        for record in CompositionOutcomeStore(outcomes_dir).load_all()
    ]
    return sorted(outcomes, key=lambda item: tuple(str(part) for part in item))


def _state_snapshot(root: Path) -> list[tuple[str, str | None]]:
    return [
        (
            path.relative_to(root).as_posix(),
            hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None,
        )
        for path in sorted(root.rglob("*"))
    ]


def _extraction_outcomes(root: Path) -> list[tuple[str, tuple[str, ...]]]:
    """Return paragraph coverage and Event presence without assigned IDs."""
    paragraphs = load_paragraph_inputs(root / "state" / "kotekomi.db", root / "state" / "archive")
    return [
        (
            paragraph.status,
            tuple(sorted(event.trigger_label for event in _profile(paragraph).events)),
        )
        for paragraph in paragraphs
    ]


def _profile(paragraph: Any) -> Any:
    from kotekomi_application.ingestion_inspection import build_profile

    return build_profile(
        text=paragraph.text,
        representation_id=paragraph.representation_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        node_start_char=paragraph.node_start_char,
        stage_outputs=paragraph.stage_outputs,
        bundle=paragraph.bundle,
    )


@pytest.fixture(scope="module")
def fresh_worker_capture(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, _RecordingConnection]:
    root = tmp_path_factory.mktemp("fresh-worker")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _install_fixtures(monkeypatch)
        connection = _run_worker(root, monkeypatch)
    assert connection.code() == 0, "Textual worker failed"
    return root / "state", connection


@pytest.fixture(scope="module")
def fresh_cli_states(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("fresh-interface-parity")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _install_fixtures(monkeypatch)
        assert _run_cli(root / "cli") == 0, "batch CLI ingestion failed"
        assert _run_plain_live(root / "plain") == 0, "plain live ingestion failed"
    return root


def test_review_board_reads_exact_completed_ingestion_without_writes(
    tmp_path: Path,
    fresh_worker_capture: tuple[Path, _RecordingConnection],
    capsys: pytest.CaptureFixture[str],
) -> None:
    from kotekomi_application.graph_patch_review import ReviewPatchBoard

    original, _ = fresh_worker_capture
    state = shutil.copytree(original, tmp_path / "state")
    config_path = write_fixture_ingestion_config(tmp_path)
    before = hashlib.sha256((state / "kotekomi.db").read_bytes()).hexdigest()
    argv = [
        "--config",
        str(config_path),
        "review",
        "board",
        "--run",
        "igr_isc01_worker",
        "--ledger-path",
        str(state / "kotekomi.db"),
        "--archive-path",
        str(state / "archive"),
    ]
    assert cli.main(argv) == 0
    board = ReviewPatchBoard.model_validate_json(capsys.readouterr().out)
    assert cli.main(argv) == 0
    assert ReviewPatchBoard.model_validate_json(capsys.readouterr().out) == board
    assert board.current_head_sha256 == board.pinned_base_sha256
    assert all(member.source_receipt_ids for member in board.members)
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        run = ledger.get_ingestion_run("igr_isc01_worker")
        assert run is not None and run.ingestion_change_set_id is not None
        change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
        assert change_set is not None
        assert {member.proposal_id for member in board.members} == set(
            change_set.proposed_change_ids
        )
        assert any(
            member.record_type == "Event" and member.disposition == "held"
            for member in board.members
        )
        assert not ledger.list_assertions()
    assert hashlib.sha256((state / "kotekomi.db").read_bytes()).hexdigest() == before
    with pytest.raises(ValueError, match="captured ingestion"):
        cli.main([*argv[:4], "--run", "igr_missing", *argv[6:]])


@pytest.mark.parametrize("cleanup_failure", [False, True])
def test_ingestion_releases_generation_resources_before_deterministic_closure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
    cleanup_failure: bool,
) -> None:
    from kotekomi_application.hybrid_document_orchestration import (
        build_hybrid_document_coverage_report,
    )
    from kotekomi_pipelines import hybrid_document_ingestion as owner

    _install_fixtures(monkeypatch)
    ledger_path = tmp_path / "state" / "kotekomi.db"
    ordering: list[str] = []
    closed_checkpoints: list[tuple[str, str | None]] = []
    closed_status: list[IngestionRunStatus] = []
    close = owner._RuntimeResources.close
    coverage = build_hybrid_document_coverage_report

    def observe_close(resources: owner._RuntimeResources) -> None:
        with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
            run_id = ledger.latest_ingestion_run_id()
            assert run_id is not None
            run = ledger.get_ingestion_run(run_id)
            assert run is not None
            closed_status.append(run.status)
            closed_checkpoints.extend(
                (checkpoint.receipt_sha256, checkpoint.graph_delta_sha256)
                for checkpoint in ledger.list_ingestion_paragraph_checkpoints(run_id)
            )
        close(resources)
        ordering.append("released")
        if cleanup_failure:
            raise RuntimeError("private fixture diagnosis")

    def observe_coverage(**kwargs: Any):
        ordering.append("coverage")
        return coverage(**kwargs)

    monkeypatch.setattr(owner._RuntimeResources, "close", observe_close)
    monkeypatch.setattr(owner, "build_hybrid_document_coverage_report", observe_coverage)
    assert _run_cli(tmp_path) == int(cleanup_failure)
    output = capsys.readouterr()
    assert ordering == ["released", "coverage"]
    assert closed_status == [IngestionRunStatus.RUNNING]
    assert closed_checkpoints and all(digest for _, digest in closed_checkpoints)
    assert "[CAPTURED]" in output.out
    if cleanup_failure:
        assert "Generation resource cleanup failed (RuntimeError)" in output.err
        assert "private fixture diagnosis" not in output.err
    else:
        assert "Generation resource cleanup failed" not in output.err
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        run_id = ledger.latest_ingestion_run_id()
        assert run_id is not None
        run = ledger.get_ingestion_run(run_id)
        assert run is not None and run.status is IngestionRunStatus.CAPTURED
        assert run.ingestion_change_set_id is not None
        assert closed_checkpoints == [
            (checkpoint.receipt_sha256, checkpoint.graph_delta_sha256)
            for checkpoint in ledger.list_ingestion_paragraph_checkpoints(run_id)
        ]
        assert not ledger.list_assertions()


def test_generation_resource_owner_attempts_every_close_preserving_first_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kotekomi_pipelines import hybrid_document_ingestion as owner
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.model_runtime import build_model_task_runtime

    config = load_config(
        config_path=write_fixture_ingestion_config(tmp_path),
        ledger_path_override=None,
        archive_path_override=None,
    )
    runtime = build_model_task_runtime(config.model_execution)
    resources = owner._RuntimeResources(config, runtime)
    calls: list[str] = []

    class CloseProbe:
        def __init__(self, name: str, failure: Exception | None = None) -> None:
            self.name, self.failure = name, failure

        def close(self) -> None:
            calls.append(self.name)
            if self.failure is not None:
                raise self.failure

    monkeypatch.setattr(
        resources, "_predicate_arguments", CloseProbe("predicate", ValueError("first"))
    )
    monkeypatch.setattr(resources, "_refined", CloseProbe("identity", RuntimeError("second")))
    monkeypatch.setattr(resources, "_fcoref", CloseProbe("coreference"))
    monkeypatch.setattr(runtime, "close", CloseProbe("runtime").close)
    with pytest.raises(ValueError, match="first") as failure:
        resources.close()
    assert calls == ["predicate", "identity", "coreference", "runtime"]
    assert failure.value.__notes__ == ["Additional resource cleanup failed (RuntimeError)."]


def test_ingestion_cleanup_does_not_replace_primary_paragraph_failure(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from kotekomi_pipelines import hybrid_document_ingestion as owner

    _install_fixtures(monkeypatch)
    close = owner._RuntimeResources.close
    calls: list[str] = []

    def paragraph_failure(**_kwargs: Any):
        calls.append("paragraph")
        raise ValueError("primary source failure")

    def cleanup_failure(resources: owner._RuntimeResources) -> None:
        close(resources)
        calls.append("released")
        raise RuntimeError("secondary cleanup failure")

    monkeypatch.setattr(owner, "_run_paragraph", paragraph_failure)
    monkeypatch.setattr(owner._RuntimeResources, "close", cleanup_failure)
    assert _run_cli(tmp_path) == 1
    assert calls == ["paragraph", "released"]
    assert "Automatic extraction could not complete (ValueError)" in capsys.readouterr().err
    with sqlite_ledger_transaction(tmp_path / "state" / "kotekomi.db", create=False) as ledger:
        run_id = ledger.latest_ingestion_run_id()
        assert run_id is not None
        run = ledger.get_ingestion_run(run_id)
        assert run is not None and run.status is IngestionRunStatus.ERROR
        assert not ledger.list_ingestion_paragraph_checkpoints(run_id)
        assert not ledger.list_assertions()


def test_saved_review_list_reuses_one_verified_source_bundle_per_command(
    tmp_path: Path,
    fresh_worker_capture: tuple[Path, _RecordingConnection],
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    import sqlite3

    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

    original, _ = fresh_worker_capture
    state = shutil.copytree(original, tmp_path / "state")
    ledger_path = state / "kotekomi.db"
    archive = state / "archive"
    config_path = write_fixture_ingestion_config(tmp_path)
    before = ledger_path.read_bytes()
    argv = [
        "--config",
        str(config_path),
        "review",
        "list",
        "--run",
        "igr_isc01_worker",
        "--format",
        "json",
    ]
    source_reads: list[str] = []
    read_references = SQLiteLedgerRepository.list_document_references_for_representation

    def count_source_reads(repository: SQLiteLedgerRepository, representation_id: str):
        source_reads.append(representation_id)
        return read_references(repository, representation_id)

    monkeypatch.setattr(
        SQLiteLedgerRepository, "list_document_references_for_representation", count_source_reads
    )
    assert cli.main(argv) == 0
    first = capsys.readouterr().out
    assert json.loads(first)["items"]
    assert len(source_reads) == 1
    assert cli.main(argv) == 0
    assert capsys.readouterr().out == first
    assert source_reads == source_reads[:1] * 2
    assert ledger_path.read_bytes() == before

    # A fresh command must still check its exact archived receipt and source bytes.
    receipt = next((archive / "extraction" / "paragraph-receipts").glob("*.json"))
    payload = receipt.read_bytes()
    receipt.write_bytes(payload + b"\n")
    with pytest.raises(ValueError, match="canonical|digest|receipt"):
        cli.main(argv)
    receipt.write_bytes(payload)
    assert ledger_path.read_bytes() == before
    with sqlite3.connect(ledger_path) as connection:
        connection.execute("DROP TRIGGER immutable_text_views_no_update")
        row = connection.execute("SELECT id, payload_json FROM text_views LIMIT 1").fetchone()
        assert row is not None
        record_id, raw = row
        record = json.loads(raw)
        record["text"] += " tampered"
        connection.execute(
            "UPDATE text_views SET payload_json = ? WHERE id = ?",
            (json.dumps(record), record_id),
        )
    tampered = ledger_path.read_bytes()
    with pytest.raises(ValueError, match="content_digest"):
        cli.main(argv)
    assert ledger_path.read_bytes() == tampered


def test_ingestion_extraction_is_interface_independent(
    tmp_path: Path, fresh_cli_states: Path, fresh_worker_capture: tuple[Path, _RecordingConnection]
) -> None:
    # Replay opens a Ledger transaction, so give it test-local copies.
    for name in ("cli", "plain"):
        shutil.copytree(fresh_cli_states / name / "state", tmp_path / name / "state")
    state, _ = fresh_worker_capture
    shutil.copytree(state, tmp_path / "worker" / "state")

    baseline = _extraction_outcomes(tmp_path / "cli")
    assert any(labels for _, labels in baseline), "batch CLI must realize an Event"
    for name in ("plain", "worker"):
        assert _extraction_outcomes(tmp_path / name) == baseline, name


def test_ordinary_ingestion_uses_one_model_runtime_and_retains_manual_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from kotekomi_pipelines.config import ModelExecutionConfig
    from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

    _install_fixtures(monkeypatch)
    original = FixtureModelTaskRuntime.__init__
    constructions: list[ModelExecutionConfig] = []

    def counted(runtime: FixtureModelTaskRuntime, config: ModelExecutionConfig) -> None:
        constructions.append(config)
        original(runtime, config)

    monkeypatch.setattr(FixtureModelTaskRuntime, "__init__", counted)
    assert _run_cli(tmp_path) == 0
    assert _composition_outcomes(tmp_path)
    assert list((tmp_path / "state" / "token-artifacts").rglob("*.json"))
    assert len(constructions) == 1


def test_exact_whole_paragraph_hp4_replay_carries_the_same_review_artifact(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from dataclasses import replace

    from kotekomi_application.ingestion_event_inputs import ingestion_event_inputs
    from kotekomi_application.ingestion_token_artifact import replay_whole_paragraph_analysis
    from kotekomi_application.linguistic_analysis import (
        LinguisticAnalysisInput,
        LinguisticAnalyzerIdentity,
    )
    from kotekomi_pipelines.ingestion_composition_pass import compose_ingested_run

    from packages.pipelines.tests.test_quoted_subject_review import QuotationPdfParser

    _install_fixtures(monkeypatch)
    source = "HealthyJoCo share Plan."
    from kotekomi_adapters import DoclingPdfParserConfig

    def parser(_: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser(source)

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    assert _run_cli(tmp_path) == 0
    state = tmp_path / "state"
    ledger_path, archive = state / "kotekomi.db", state / "archive"
    with sqlite_ledger_transaction(ledger_path, create=False) as ledger:
        run_id = ledger.latest_ingestion_run_id()
        assert run_id is not None
    paragraphs = load_paragraph_inputs(ledger_path, archive)
    (paragraph,) = tuple(item for item in paragraphs if _profile(item).events)
    event_inputs = ingestion_event_inputs(
        source_text=paragraph.text,
        representation_id=paragraph.representation_id,
        paragraph_node_id=paragraph.paragraph_node_id,
        node_start_char=paragraph.node_start_char,
        stage_outputs=paragraph.stage_outputs,
        bundle=paragraph.bundle,
    )
    (artifact_path,) = tuple((state / "token-artifacts").glob("*.json"))
    retained_bytes = artifact_path.read_bytes()
    before = _composition_outcomes(tmp_path)
    original_ledger = ledger_path.read_bytes()

    class CountedAnalyzer(_ChosenAnalyzer):
        def __init__(self) -> None:
            super().__init__()
            self.calls: list[str] = []

        @property
        def configured_identity(self) -> LinguisticAnalyzerIdentity:
            return LinguisticAnalyzerIdentity(
                self.producer_id, self.model_id, "1", self.resource_identity
            )

        def analyze(self, request: LinguisticAnalysisInput):
            self.calls.append(request.source_text)
            return super().analyze(request)

    from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview

    hp4 = paragraph.stage_outputs["hp4_event_triggers"]
    assert isinstance(hp4, HybridEventTriggerPreview)
    (trace,) = tuple(t for t in hp4.traces if t.stage_id == "linguistic_analysis")
    assert trace.input["source_copy_text"] == paragraph.text == source
    assert trace.source_text_sha256 == hashlib.sha256(source.encode()).hexdigest()
    analyzer = CountedAnalyzer()
    compose_ingested_run(
        ledger_path=ledger_path,
        archive_path=archive,
        analyzer=analyzer,
        ingestion_run_id=run_id,
    )
    assert not analyzer.calls, "The exact whole paragraph already ran the same analyzer in HP4."
    assert artifact_path.read_bytes() == retained_bytes
    assert _composition_outcomes(tmp_path) == before
    assert ledger_path.read_bytes() == original_ledger

    segments = frozenset(e.source_segment_id for e in event_inputs)
    expected = analyzer.configured_identity
    assert (
        replay_whole_paragraph_analysis(
            source_text=paragraph.text,
            traces=(trace,),
            event_segment_ids=segments,
            expected_identity=replace(expected, resource_identity="d" * 64),
        )
        is None
    )
    assert (
        replay_whole_paragraph_analysis(
            source_text=paragraph.text + " New sentence.",
            traces=(trace,),
            event_segment_ids=segments,
            expected_identity=expected,
        )
        is None
    )
    normalized = paragraph.text + " "
    normalized_trace = trace.model_copy(
        update={"source_text_sha256": hashlib.sha256(normalized.encode()).hexdigest()}
    )
    assert (
        replay_whole_paragraph_analysis(
            source_text=normalized,
            traces=(normalized_trace,),
            event_segment_ids=segments,
            expected_identity=expected,
        )
        is None
    )
    with pytest.raises(ValueError, match="competing whole-source"):
        replay_whole_paragraph_analysis(
            source_text=paragraph.text,
            traces=(trace, trace),
            event_segment_ids=segments,
            expected_identity=expected,
        )
    wrong = trace.model_copy(update={"input": {**trace.input, "source_copy_text": "tampered"}})
    with pytest.raises(ValueError, match="linguistic input"):
        replay_whole_paragraph_analysis(
            source_text=paragraph.text,
            traces=(wrong,),
            event_segment_ids=segments,
            expected_identity=expected,
        )

    analyzer.resource_identity = "d" * 64
    compose_ingested_run(
        ledger_path=ledger_path,
        archive_path=archive,
        analyzer=analyzer,
        ingestion_run_id=run_id,
    )
    assert analyzer.calls == [paragraph.text]
    # Changed analyzer identity is visible rather than silently reusing a prior parse.
    assert artifact_path.read_bytes() != retained_bytes
    assert _composition_outcomes(tmp_path) == before
    assert ledger_path.read_bytes() == original_ledger

    # The same command on a fresh source uses the exact HP4 call once, not
    # one call in HP4 and a second identical call after capture.
    fresh_analyzer = CountedAnalyzer()
    with monkeypatch.context() as local:
        install_ingestion_analysis_fixtures(local, analyzer=fresh_analyzer)
        assert _run_cli(tmp_path / "fresh") == 0
    assert fresh_analyzer.calls == [source]
    (fresh_artifact,) = tuple((tmp_path / "fresh/state/token-artifacts").glob("*.json"))
    assert fresh_artifact.read_bytes() == retained_bytes
    assert _composition_outcomes(tmp_path / "fresh") == before


def test_all_fresh_interfaces_persist_the_same_composition_outcomes(
    fresh_cli_states: Path, fresh_worker_capture: tuple[Path, _RecordingConnection]
) -> None:
    """ISC-01-A/B: presentation mode must not change persisted composition."""
    state, _ = fresh_worker_capture
    baseline = _composition_outcomes(state.parent)
    assert baseline, "the Textual worker already persists composition outcomes"
    for name in ("cli", "plain"):
        assert _composition_outcomes(fresh_cli_states / name) == baseline, name


def test_live_session_receives_final_composition_outcomes(
    fresh_worker_capture: tuple[Path, _RecordingConnection],
) -> None:
    """ISC-01-C: the live screen sees final outcomes without reopening replay."""
    _, connection = fresh_worker_capture

    event_snapshots = [s for s in connection.snapshots() if s.profile.events]
    assert event_snapshots, "the chosen paragraph must realize an Event"
    latest = event_snapshots[-1]
    assert latest.profile.composition, (
        "the last published snapshot for an Event paragraph must carry composition outcomes"
    )
    statuses = {annotation.status for annotation in latest.profile.composition}
    assert statuses <= {"held", "composed"}


@pytest.mark.parametrize("interface", ["plain", "worker"])
def test_snapshot_delivery_error_leaves_ingestion_captured(
    interface: str,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    _install_fixtures(monkeypatch)
    if interface == "plain":

        def fail_render(*_args: object) -> str:
            monkeypatch.setattr(live, "render_live_block", render_live_block)
            raise ValueError("fixture paragraph render failure")

        monkeypatch.setattr(live, "render_live_block", fail_render)
        assert _run_plain_live(tmp_path) == 0
        output = capsys.readouterr()
        assert output.err == "Presentation error: fixture paragraph render failure\n"
        assert "[CAPTURED]" in output.out
    else:

        def fail_paragraph_frame(connection: Connection, event: ProcessEvent) -> None:
            if isinstance(event, ParagraphEvent):
                monkeypatch.setattr(ingestion_worker, "send_event", send_event)
                raise OSError("fixture paragraph delivery failure")
            send_event(connection, event)

        monkeypatch.setattr(ingestion_worker, "send_event", fail_paragraph_frame)
        result = _run_worker(tmp_path, monkeypatch)
        assert result.code() == 0
        assert result.error_text() == "Presentation error: fixture paragraph delivery failure"
        assert any(snapshot.profile.composition for snapshot in result.snapshots())

    state = tmp_path / "state"
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as repository:
        (run,) = repository.list_ingestion_runs()
    assert run.status is IngestionRunStatus.CAPTURED
    assert any(events for _, events in _extraction_outcomes(tmp_path))
    assert _composition_outcomes(tmp_path)


@pytest.fixture(scope="module")
def post_capture_failure(
    tmp_path_factory: pytest.TempPathFactory,
) -> tuple[Path, _RecordingConnection]:
    """Capture the worker's post-intake failure for read-only inspection."""
    from kotekomi_pipelines import ingestion_workflow

    root = tmp_path_factory.mktemp("post-capture-failure")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _install_fixtures(monkeypatch)
        monkeypatch.setattr(ingestion_workflow, "compose_ingested_run", _raise_composition_outage)
        connection = _run_worker(root, monkeypatch)
    return root, connection


def test_post_capture_composition_failure_is_a_typed_terminal_fact(
    post_capture_failure: tuple[Path, _RecordingConnection],
) -> None:
    """A Composition exception after capture preserves the run and the exit code."""
    worker, connection = post_capture_failure
    state = worker / "state"
    before = _state_snapshot(worker)
    paragraphs = load_paragraph_inputs(state / "kotekomi.db", state / "archive")
    terminal = json.loads(connection.frames[-1])

    assert terminal == {
        "kind": "finished",
        "code": 0,
        "composition_failure": {
            "ingestion_run_id": "igr_isc01_worker",
            "diagnostic": "fixture composition outage",
        },
    }, {
        "terminal_frame": terminal,
        "composition_diagnostic": connection.error_text(),
        "ingestion_run_ids": _ingestion_run_ids(state / "kotekomi.db"),
        "captured_paragraphs": [(item.ordinal, item.status) for item in paragraphs],
        "composition_outcomes": _composition_outcomes(worker),
    }
    assert connection.code() == 0
    assert "Composition pass failed: fixture composition outage" in connection.error_text()
    assert _ingestion_run_ids(state / "kotekomi.db") == ["igr_isc01_worker"]
    assert paragraphs and all(item.status == "complete" for item in paragraphs)
    assert _composition_outcomes(worker) == []
    assert _state_snapshot(worker) == before


def test_persisted_composition_outcome_survives_the_token_write_failure(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A durable outcome remains visible after Composition raises."""
    from kotekomi_pipelines.ingestion_token_artifact import LocalTokenArtifactWriter

    def fail_write(_writer: object, _artifact: object) -> None:
        raise OSError("fixture token write failure")

    _install_fixtures(monkeypatch)
    monkeypatch.setattr(LocalTokenArtifactWriter, "write", fail_write)
    connection = _run_worker(tmp_path / "worker", monkeypatch)
    state = tmp_path / "worker" / "state"
    paragraphs = load_paragraph_inputs(state / "kotekomi.db", state / "archive")
    latest = {snapshot.ordinal: snapshot for snapshot in connection.snapshots()}
    event_paragraph = next(item for item in paragraphs if _profile(item).events)
    quiet_paragraph = next(item for item in paragraphs if not _profile(item).events)
    terminal = json.loads(connection.frames[-1])

    assert terminal["code"] == 0
    assert terminal["composition_failure"] == {
        "ingestion_run_id": "igr_isc01_worker",
        "diagnostic": "fixture token write failure",
    }
    assert "Composition pass failed: fixture token write failure" in connection.error_text()
    assert _composition_outcomes(tmp_path / "worker") == [
        ("held", "artifact_persistence_failed", None, None, None)
    ]
    saved = latest[event_paragraph.ordinal].profile.composition
    assert [(item.status, item.hold_reason) for item in saved] == [
        ("held", "artifact_persistence_failed")
    ]
    assert latest[quiet_paragraph.ordinal].profile.composition == ()


def test_composition_readback_failure_keeps_the_original_diagnostic(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A readback problem cannot replace the Composition diagnostic or exit code."""
    from kotekomi_pipelines import ingestion_workflow
    from kotekomi_pipelines.ingestion_composition_pass import compose_ingested_run

    def fail_after_misbinding_outcome(*, ledger_path: Path, **arguments: Any) -> None:
        (outcome,) = compose_ingested_run(ledger_path=ledger_path, **arguments)
        store = CompositionOutcomeStore(ledger_path.parent / "composition-outcomes")
        misbound = EventCompositionRecord.model_validate(
            outcome.model_dump() | {"event_id": "sge_fixture_other_event"}
        )
        store.save_at(store.root / f"{outcome.event_id}.json", misbound)
        _raise_composition_outage()

    _install_fixtures(monkeypatch)
    monkeypatch.setattr(ingestion_workflow, "compose_ingested_run", fail_after_misbinding_outcome)
    connection = _run_worker(tmp_path / "worker", monkeypatch)

    assert FinishedEvent.model_validate_json(connection.frames[-1]) == FinishedEvent(
        code=0,
        composition_failure=CompositionFailure(
            ingestion_run_id="igr_isc01_worker", diagnostic="fixture composition outage"
        ),
    )
    assert "Composition pass failed: fixture composition outage" in connection.error_text()
    mismatch = "Composition outcome filename and Event ID disagree."
    assert mismatch not in connection.error_text()
    assert any(
        text.startswith("Composition readback failed") and mismatch in text
        for text, is_error in connection.text_events()
        if not is_error
    )
    event_snapshots = [snapshot for snapshot in connection.snapshots() if snapshot.profile.events]
    assert event_snapshots
    assert event_snapshots[-1].error is None
    assert event_snapshots[-1].profile.composition == ()


def test_stored_replay_starts_no_ingestion(
    capsys: pytest.CaptureFixture[str],
    post_capture_failure: tuple[Path, _RecordingConnection],
) -> None:
    """ISC-01-D: stored replay stays read-only and starts no ingestion."""
    worker, _ = post_capture_failure
    state = worker / "state"
    assert not (state / "composition-outcomes").exists()
    before = _state_snapshot(worker)

    assert live.main(["--state-root", str(state), "--plain"]) == 0
    output = capsys.readouterr()
    assert not output.err
    assert "└─ Mention" in output.out
    assert _ingestion_run_ids(state / "kotekomi.db") == ["igr_isc01_worker"]
    assert _state_snapshot(worker) == before


def test_plain_replay_reports_stale_composition_source_digest(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    fresh_worker_capture: tuple[Path, _RecordingConnection],
) -> None:
    retained_state, _ = fresh_worker_capture
    state = shutil.copytree(retained_state, tmp_path / "state")
    store = CompositionOutcomeStore(state / "composition-outcomes")
    (outcome,) = store.load_all()
    store.save(
        EventCompositionRecord.model_validate(
            outcome.model_dump() | {"source_text_sha256": "0" * 64}
        )
    )
    before = _state_snapshot(state)

    for command in (live.main, transport.main):
        assert command(["--state-root", str(state), "--plain"]) == 1, command.__module__
        output = capsys.readouterr()
        assert output.err == (
            "Presentation error: Composition inspection source digest differs from the paragraph.\n"
        )
        assert output.out == ""
        assert _state_snapshot(state) == before


def _ingestion_run_ids(ledger_path: Path) -> list[str]:
    with sqlite_ledger_transaction(ledger_path, create=False) as repository:
        return sorted(run.id for run in repository.list_ingestion_runs())


def test_failure_reports_on_the_error_stream_only(tmp_path: Path) -> None:
    """Characterization: a missing source reports on the error stream."""
    out, err = io.StringIO(), io.StringIO()
    code = ingestion_workflow.ingest_user_file(
        config_path=write_fixture_ingestion_config(tmp_path),
        source_file_path=tmp_path / "missing.txt",
        source_url=SOURCE_URL,
        stdout=out,
        stderr=err,
    )
    assert code == 1
    assert "not found" in err.getvalue()


def test_failed_admission_reports_the_original_failure(tmp_path: Path) -> None:
    """P2: a failure before admission keeps the ingestion failure result."""
    from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

    out, err = io.StringIO(), io.StringIO()
    result = run_ingestion_workflow(
        config_path=tmp_path / "missing.toml",
        source_file_path=PDF_FIXTURE,
        source_url=SOURCE_URL,
        stdout=out,
        stderr=err,
    )

    assert result.ingestion_code != 0
    assert result.ingestion_run_id is None
    assert result.composition_records == ()
    assert err.getvalue().strip()


def test_composition_failure_requires_the_captured_exit_code() -> None:
    with pytest.raises(ValueError):
        FinishedEvent(
            code=1,
            composition_failure=CompositionFailure(
                ingestion_run_id="igr_isc01_worker",
                diagnostic="fixture composition outage",
            ),
        )


@pytest.mark.parametrize(
    "legacy_policy",
    (
        "hybrid_standing_fact_v7",
        "hybrid_standing_fact_v8",
        "hybrid_standing_fact_v9",
        "hybrid_event_semantics_v7",
        "hybrid_event_semantics_v20",
    ),
)
def test_stage_route_policy_invalidates_only_new_ingestion_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, legacy_policy: str
) -> None:
    from kotekomi_adapters import LocalArchiveStore
    from kotekomi_application import (
        hybrid_event_semantics,
        hybrid_event_semantics_preview,
        hybrid_standing_facts,
    )
    from kotekomi_application.hybrid_document_orchestration import (
        HybridPolicyPin,
        HybridStageId,
        hybrid_paragraph_receipt_from_bytes,
        load_hybrid_pipeline_policy_manifest,
        validate_event_semantics_route_policy,
        validate_hybrid_paragraph_receipt,
        validate_standing_fact_route_policy,
    )
    from kotekomi_pipelines import hybrid_document_ingestion

    event = legacy_policy.startswith("hybrid_event_semantics_")
    stage_id = HybridStageId.HP6_EVENT_SEMANTICS if event else HybridStageId.HP10_STANDING_FACTS
    policy_prefix = legacy_policy.rsplit("v", 1)[0] + "v"
    current_policy = (
        hybrid_event_semantics.HYBRID_EVENT_SEMANTICS_POLICY_ID
        if event
        else hybrid_standing_facts.HYBRID_STANDING_FACT_POLICY_ID
    )
    error = "Event semantics route policy" if event else "Standing Fact route policy"

    _install_fixtures(monkeypatch)
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")

    def retained(run_id: str) -> tuple[tuple[str, str, bytes], ...]:
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            checkpoints = ledger.list_ingestion_paragraph_checkpoints(run_id)
            assert checkpoints
            records: list[tuple[str, str, bytes]] = []
            for checkpoint in checkpoints:
                receipt = hybrid_paragraph_receipt_from_bytes(
                    archive.read_hybrid_paragraph_receipt(checkpoint.receipt_id)
                )
                (stage,) = [record for record in receipt.stages if record.stage_id == stage_id]
                assert stage.output_id is not None
                if event:
                    raw, preview = archive.read_hybrid_event_semantics_preview(stage.output_id)
                    assert (
                        hybrid_event_semantics_preview.load_hybrid_event_semantics_preview(
                            stage.output_id, ledger, archive
                        )
                        == preview
                    )
                    assert (
                        hybrid_event_semantics.canonical_hybrid_event_semantics_preview_bytes(
                            preview
                        )
                        == raw
                    )
                    policy = preview.route_policy_id or legacy_policy
                else:
                    raw = archive.read_standing_fact_plan(stage.output_id)
                    plan = hybrid_standing_facts.load_standing_fact_plan(
                        stage.output_id, ledger, archive
                    )
                    assert hybrid_standing_facts.canonical_standing_fact_plan_bytes(plan) == raw
                    policy = plan.policy_id
                records.append((receipt.id, policy, raw))
        return tuple(records)

    with monkeypatch.context() as legacy:
        if event:
            legacy.setattr(
                hybrid_document_ingestion, "HYBRID_EVENT_SEMANTICS_POLICY_ID", legacy_policy
            )
            legacy.setattr(
                hybrid_event_semantics_preview, "HYBRID_EVENT_SEMANTICS_POLICY_ID", legacy_policy
            )
            common = hybrid_event_semantics_preview._preview_common

            def historical_preview_fields(*args: object, **kwargs: object) -> dict[str, object]:
                # v7 persisted no explicit route-policy field.
                fields = common(*args, **kwargs)  # type: ignore[arg-type]
                fields.pop("route_policy_id")
                return fields

            if legacy_policy == "hybrid_event_semantics_v7":
                legacy.setattr(
                    hybrid_event_semantics_preview, "_preview_common", historical_preview_fields
                )
        else:
            legacy.setattr(
                hybrid_document_ingestion, "HYBRID_STANDING_FACT_POLICY_ID", legacy_policy
            )
            legacy.setattr(hybrid_standing_facts, "HYBRID_STANDING_FACT_POLICY_ID", legacy_policy)
        first = _run_worker(tmp_path, monkeypatch, run_id="igr_policy_before")
    assert first.code() == 0
    original = retained("igr_policy_before")
    assert {policy for _, policy, _ in original} == {legacy_policy}

    second = _run_worker(tmp_path, monkeypatch, run_id="igr_policy_after")
    assert second.code() == 0
    assert second.snapshots() and not any(
        snapshot.receipt_reused for snapshot in second.snapshots()
    )
    current = retained("igr_policy_after")
    assert {policy for _, policy, _ in current} == {current_policy}
    assert {receipt for receipt, _, _ in original}.isdisjoint(receipt for receipt, _, _ in current)

    # Splice genuine persisted stage bytes between ordinary manifests in both directions.
    # The receipt identity and stage digest are valid; Work must still reject another policy.
    old_receipt, new_receipt = (
        hybrid_paragraph_receipt_from_bytes(archive.read_hybrid_paragraph_receipt(rows[0][0]))
        for rows in (original, current)
    )
    with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
        for receiving, supplying in ((new_receipt, old_receipt), (old_receipt, new_receipt)):
            manifest = load_hybrid_pipeline_policy_manifest(receiving.policy_manifest_id, archive)
            work = next(
                w for w in manifest.work_items if w.paragraph_node_id == receiving.paragraph_node_id
            )
            replacement = next(stage for stage in supplying.stages if stage.stage_id == stage_id)
            assert replacement.output_id is not None
            changes = receiving.proposed_change_ids
            if not event:
                supplying_plan = hybrid_standing_facts.load_standing_fact_plan(
                    replacement.output_id, ledger, archive
                )
                changes = tuple(sorted(c.id for c in supplying_plan.proposed_changes))
            forged = receiving.model_copy(
                update={
                    "stages": tuple(
                        replacement if stage.stage_id == replacement.stage_id else stage
                        for stage in receiving.stages
                    ),
                    "proposed_change_ids": changes,
                }
            )
            with pytest.raises(ValueError, match=error):
                validate_hybrid_paragraph_receipt(forged, manifest, work, ledger, archive)

        manifest = load_hybrid_pipeline_policy_manifest(new_receipt.policy_manifest_id, archive)
        stage = next(stage for stage in new_receipt.stages if stage.stage_id == stage_id)
        assert stage.output_id is not None
        if event:
            hp6 = hybrid_event_semantics_preview.load_hybrid_event_semantics_preview(
                stage.output_id, ledger, archive
            )

            def validate(pins: tuple[HybridPolicyPin, ...]) -> None:
                validate_event_semantics_route_policy(pins, hp6)
        else:
            hp10 = hybrid_standing_facts.load_standing_fact_plan(stage.output_id, ledger, archive)

            def validate(pins: tuple[HybridPolicyPin, ...]) -> None:
                validate_standing_fact_route_policy(pins, hp10)

        pins = tuple(
            pin
            for pin in manifest.pins
            if pin.identity.startswith(policy_prefix) and pin.kind != "ontology"
        )
        (pin,) = pins
        validate(manifest.pins)
        for altered in (
            (),
            (pin, pin),
            (pin.model_copy(update={"kind": "model_resource"}),),
            (pin.model_copy(update={"sha256": "0" * 64}),),
            (
                *pins,
                HybridPolicyPin(kind="policy", identity=policy_prefix + "99", sha256="1" * 64),
            ),
        ):
            with pytest.raises(ValueError, match=error):
                validate(altered)

    third = _run_worker(tmp_path, monkeypatch, run_id="igr_policy_again")
    assert third.code() == 0
    assert any(snapshot.receipt_reused for snapshot in third.snapshots())
    assert retained("igr_policy_again") == current
    assert retained("igr_policy_before") == original


def test_reused_event_reports_the_newer_saved_outcome(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fresh_worker_capture: tuple[Path, _RecordingConnection],
) -> None:
    """A run's Event is read from the current Event-keyed store, not its attempt."""
    from kotekomi_pipelines.ingestion_composition_inspection import (
        InspectCompositionOutcomesInput,
        inspect_composition_outcomes,
    )

    _install_fixtures(monkeypatch)
    root = tmp_path / "reuse"
    retained_state, _ = fresh_worker_capture
    state = shutil.copytree(retained_state, root / "state")
    second = _run_worker(root, monkeypatch, run_id="igr_isc01_second")
    assert second.code() == 0
    assert any(snapshot.receipt_reused for snapshot in second.snapshots())

    first_events = [
        (event.event_id, paragraph.ordinal + 1)
        for paragraph in load_paragraph_inputs(
            state / "kotekomi.db", state / "archive", ingestion_run_id="igr_isc01_worker"
        )
        for event in _profile(paragraph).events
    ]
    second_events = [
        (event.event_id, paragraph.ordinal + 1)
        for paragraph in load_paragraph_inputs(
            state / "kotekomi.db", state / "archive", ingestion_run_id="igr_isc01_second"
        )
        for event in _profile(paragraph).events
    ]
    assert first_events == second_events
    assert len(first_events) == 1
    event_id, paragraph = first_events[0]

    store = CompositionOutcomeStore(state / "composition-outcomes")
    current = store.load(event_id)
    store.save(
        EventCompositionRecord(
            event_id=current.event_id,
            source_text_sha256=current.source_text_sha256,
            status=EventCompositionStatus.HELD,
            hold_reason="selection_gap",
        )
    )
    result = inspect_composition_outcomes(
        InspectCompositionOutcomesInput(
            ledger_path=state / "kotekomi.db",
            archive_path=state / "archive",
            ingestion_run_id="igr_isc01_worker",
        )
    )

    assert result.total_events == 1
    assert result.counts == {"composed": 0, "held": 1, "missing": 0, "invalid": 0}
    assert [(row.event_id, row.status, row.paragraphs, row.hold_reason) for row in result.rows] == [
        (event_id, "held", (paragraph,), "selection_gap")
    ]


def test_composition_inspection_reopens_a_failed_run_without_writes(
    post_capture_failure: tuple[Path, _RecordingConnection],
    capsys: pytest.CaptureFixture[str],
) -> None:
    """A retained post-capture failure is inspectable with no analyzer or writes."""
    worker, connection = post_capture_failure
    assert json.loads(connection.frames[-1])["composition_failure"]["diagnostic"] == (
        "fixture composition outage"
    )
    snapshots = {snapshot.ordinal: snapshot for snapshot in connection.snapshots()}
    expected = {
        (event.event_id, ordinal + 1)
        for ordinal, snapshot in snapshots.items()
        for event in snapshot.profile.events
    }
    assert expected
    assert _composition_outcomes(worker) == []
    before = _state_snapshot(worker)

    config = worker / "kotekomi.toml"
    command = ["--config", str(config), "ingestions", "composition", "igr_isc01_worker"]
    assert cli.main([*command, "--format", "json"]) == 0
    output = capsys.readouterr()
    assert not output.err
    payload = json.loads(output.out)
    assert payload["ingestion_run_id"] == "igr_isc01_worker"
    assert payload["total_events"] == len(expected)
    assert payload["counts"] == {
        "composed": 0,
        "held": 0,
        "missing": len(expected),
        "invalid": 0,
    }
    rows = payload["events"]
    assert len(rows) == len(expected)
    assert {(row["event_id"], tuple(row["paragraphs"]), row["status"]) for row in rows} == {
        (event_id, (paragraph,), "missing") for event_id, paragraph in expected
    }
    assert _state_snapshot(worker) == before


def test_specialist_policy_pins_ordinary_paragraph_receipts(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from dataclasses import replace

    from kotekomi_adapters import LocalArchiveStore
    from kotekomi_application.hybrid_document_orchestration import (
        HybridStageId,
        hybrid_paragraph_receipt_from_bytes,
        hybrid_pipeline_policy_manifest_from_bytes,
    )
    from kotekomi_application.hybrid_event_semantics import HybridEventSemanticsPreview
    from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
    from kotekomi_application.ingestion_execution import AssignedIngestionRunIdFactory
    from kotekomi_application.linguistic_analysis import (
        LinguisticAnalysis,
        LinguisticAnalysisInput,
        LinguisticToken,
        UniversalPartOfSpeech,
    )
    from kotekomi_application.predicate_argument_receipt import (
        PREDICATE_ARGUMENT_OBSERVATION_STAGE,
        PREDICATE_ARGUMENT_RESOURCE_PIN,
        PREDICATE_ARGUMENT_STAGE,
        PredicateRoleInterval,
        validate_predicate_argument_policy,
    )

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        VERB,
        install_predicate_argument_fixture,
    )

    class FullCoverageAnalyzer(_ChosenAnalyzer):
        """Fixture annotation includes all nonspace Source characters."""

        def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
            base = super().analyze(request)
            source = request.source_text
            covered = {i for token in base.tokens for i in range(token.start, token.end)}
            root = next((t.token_id for t in base.tokens if t.head_token_id is None), None)
            extra: list[LinguisticToken] = []
            for index, character in enumerate(source):
                if index in covered or character.isspace():
                    continue
                token_id = f"t{len(base.tokens) + len(extra) + 1}"
                extra.append(
                    LinguisticToken(
                        token_id=token_id,
                        sentence_id="s1",
                        text=character,
                        start=index,
                        end=index + 1,
                        lemma=character,
                        part_of_speech=UniversalPartOfSpeech.PUNCTUATION,
                        dependency_relation="punct" if root else "root",
                        head_token_id=root,
                    )
                )
                root = root or token_id
            tokens = sorted((*base.tokens, *extra), key=lambda t: t.start)
            ids = {t.token_id: f"t{index}" for index, t in enumerate(tokens, 1)}
            return replace(
                base,
                tokens=tuple(
                    replace(
                        t,
                        token_id=ids[t.token_id],
                        head_token_id=ids[t.head_token_id] if t.head_token_id else None,
                    )
                    for t in tokens
                ),
            )

    install_ingestion_analysis_fixtures(monkeypatch, analyzer=FullCoverageAnalyzer())
    state = tmp_path / "state"
    archive = LocalArchiveStore(state / "archive")
    fixture = install_predicate_argument_fixture(
        monkeypatch,
        tmp_path,
        lambda window: (
            (
                (
                    PredicateRoleInterval(
                        label="PRED", start=window.index(VERB), end=window.index(VERB) + 1
                    ),
                ),
            )
            if VERB in window
            else ()
        ),
    )

    def saved(run_id: str) -> tuple[tuple[str, str | None, int], ...]:
        with sqlite_ledger_transaction(state / "kotekomi.db", create=False) as ledger:
            checkpoints = ledger.list_ingestion_paragraph_checkpoints(run_id)
            assert checkpoints
            rows: list[tuple[str, str | None, int]] = []
            for checkpoint in checkpoints:
                receipt = hybrid_paragraph_receipt_from_bytes(
                    archive.read_hybrid_paragraph_receipt(checkpoint.receipt_id)
                )
                manifest = hybrid_pipeline_policy_manifest_from_bytes(
                    archive.read_hybrid_pipeline_policy_manifest(receipt.policy_manifest_id)
                )
                pin = next(
                    (
                        p.sha256
                        for p in manifest.pins
                        if p.identity == PREDICATE_ARGUMENT_RESOURCE_PIN
                    ),
                    None,
                )
                outputs = {
                    stage.stage_id: stage.output_id
                    for stage in receipt.stages
                    if stage.output_id is not None
                }
                if (
                    HybridStageId.HP4_EVENT_TRIGGERS not in outputs
                    or HybridStageId.HP6_EVENT_SEMANTICS not in outputs
                ):
                    rows.append((receipt.id, pin, 0))
                    continue
                _, parent = archive.read_hybrid_event_trigger_preview(
                    outputs[HybridStageId.HP4_EVENT_TRIGGERS]
                )
                _, hp6 = archive.read_hybrid_event_semantics_preview(
                    outputs[HybridStageId.HP6_EVENT_SEMANTICS]
                )
                assert isinstance(parent, HybridEventTriggerPreview)
                assert isinstance(hp6, HybridEventSemanticsPreview)
                traces = tuple(t for t in hp6.traces if t.stage_id == PREDICATE_ARGUMENT_STAGE)
                validate_predicate_argument_policy(
                    parent, hp6.traces, pin, native_discovery=pin is not None
                )
                if traces:
                    assert any(
                        t.stage_id == PREDICATE_ARGUMENT_OBSERVATION_STAGE for t in parent.traces
                    )
                if traces and pin:
                    with pytest.raises(ValueError, match="fingerprint|coverage"):
                        validate_predicate_argument_policy(parent, hp6.traces, "f" * 64)
                    with pytest.raises(ValueError, match="fingerprint|coverage"):
                        validate_predicate_argument_policy(parent, (), pin)
                    with pytest.raises(ValueError, match="unconfigured"):
                        validate_predicate_argument_policy(parent, hp6.traces, None)
                rows.append((receipt.id, pin, len(traces)))
            return tuple(rows)

    def ordinary(run_id: str, config: Path) -> None:
        output, errors = io.StringIO(), io.StringIO()
        result = ingestion_workflow.run_user_ingestion(
            config_path=config,
            source_file_path=PDF_FIXTURE,
            source_url=SOURCE_URL,
            stdout=output,
            stderr=errors,
            ingestion_run_id_factory=AssignedIngestionRunIdFactory(run_id),
        )
        assert result.code == 0, errors.getvalue()
        assert not errors.getvalue(), errors.getvalue()

    ordinary("igr_specialist_off", write_fixture_ingestion_config(tmp_path))
    original = saved("igr_specialist_off")
    assert all(pin is None and count == 0 for _, pin, count in original)
    assert fixture.batches == 0
    ordinary("igr_specialist_on", fixture.config_on())
    current = saved("igr_specialist_on")
    assert all(pin for _, pin, _ in current) and sum(count for _, _, count in current) > 0
    assert {key for key, _, _ in current}.isdisjoint(key for key, _, _ in original)
    from kotekomi_adapters.extraction_view.render import profile_annotations
    from kotekomi_application.ingestion_inspection import build_profile
    from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

    def visible_native(run_id: str) -> tuple[str, ...]:
        records: list[str] = []
        for paragraph in load_paragraph_inputs(
            state / "kotekomi.db", state / "archive", ingestion_run_id=run_id
        ):
            profile = build_profile(
                text=paragraph.text,
                representation_id=paragraph.representation_id,
                paragraph_node_id=paragraph.paragraph_node_id,
                node_start_char=paragraph.node_start_char,
                stage_outputs=paragraph.stage_outputs,
                bundle=paragraph.bundle,
            )
            annotations = {a.key: a for a in profile_annotations(profile)}
            for r in profile.records:
                if r.record_type == "PredicateArgumentRoleCandidate":
                    assert r.data["authority"] == "source_candidate_only"
                    assert r.data["frame_status"] == "held"
                    assert r.data["hold_reason"] == "argument_missing"
                    assert r.data["role_label"] == "PRED"
                    assert r.spans[0].text == VERB
                    assert "held" in annotations[r.key].label
                    records.append(r.record_id)
        return tuple(records)

    assert not visible_native("igr_specialist_off")
    visible_on = visible_native("igr_specialist_on")
    assert visible_on
    sent = fixture.batches
    ordinary("igr_specialist_repeat", fixture.config_on())
    assert fixture.batches == sent and saved("igr_specialist_repeat") == current
    assert visible_native("igr_specialist_repeat") == visible_on
    (fixture.model_directory / "model.pt").write_bytes(b"changed fixture")
    ordinary("igr_specialist_changed", fixture.config_on())
    assert fixture.batches > sent
    newer = saved("igr_specialist_changed")
    assert {key for key, _, _ in newer}.isdisjoint(key for key, _, _ in current)
    assert saved("igr_specialist_on") == current and saved("igr_specialist_off") == original

    # A genuinely changed configured resource cannot silently reuse the earlier plan.
    (fixture.model_directory / "model.pt").write_bytes(b"unavailable fixture")
    fixture.fail = True
    output, errors = io.StringIO(), io.StringIO()
    result = ingestion_workflow.run_user_ingestion(
        config_path=fixture.config_on(),
        source_file_path=PDF_FIXTURE,
        source_url=SOURCE_URL,
        stdout=output,
        stderr=errors,
        ingestion_run_id_factory=AssignedIngestionRunIdFactory("igr_specialist_failed"),
    )
    assert result.code != 0
    assert "Configured predicate-argument specialist could not complete." in errors.getvalue()
    assert saved("igr_specialist_changed") == newer
