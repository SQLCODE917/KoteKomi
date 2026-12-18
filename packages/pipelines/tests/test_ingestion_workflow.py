"""ISC-01: every fresh-ingestion interface persists the same composition outcomes.

The deterministic fixtures supply analyzer and model output only.
Ingestion, composition, persistence, and replay run through production code.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import contextlib
import hashlib
import io
import json
import os
import shutil
from pathlib import Path
from typing import Any, cast

import pytest
from kotekomi_adapters.composition_outcome_store import CompositionOutcomeStore
from kotekomi_application import (
    EventCompositionRecord,
    EventCompositionStatus,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticToken,
    UniversalPartOfSpeech,
)
from kotekomi_application.ingestion_execution import IngestionProcessRequest
from kotekomi_application.ingestion_inspection import ParagraphSnapshot
from kotekomi_application.source_occurrences import source_occurrences
from kotekomi_pipelines import cli
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureLinguisticAnalyzer
from kotekomi_pipelines.replay_reader import live
from kotekomi_pipelines.replay_reader.ingestion_worker import run_ingestion_worker
from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

PDF_FIXTURE = (
    Path(__file__).resolve().parents[2]
    / "adapters"
    / "tests"
    / "fixtures"
    / "pdf"
    / "2025-community-health-improvement-plan-press-release.pdf"
)
SOURCE_URL = "https://example.test/pdf"
VERB = "share"
SUBJECT = "HealthyJoCo"
OBJECT = "Plan"


class _ChosenAnalyzer:
    """Deterministic analyzer: one verb root with a subject and an object."""

    def __init__(self) -> None:
        self._fallback = _FixtureLinguisticAnalyzer()

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        occurrences = source_occurrences(request.source_text)
        texts = {occurrence.text for occurrence in occurrences}
        if VERB not in texts or SUBJECT not in texts:
            return self._fallback.analyze(request)
        verb_id = next(
            f"t{index}"
            for index, occurrence in enumerate(occurrences, start=1)
            if occurrence.text == VERB
        )
        tokens: list[LinguisticToken] = []
        for index, occurrence in enumerate(occurrences, start=1):
            token_id = f"t{index}"
            if token_id == verb_id:
                part, relation, head = UniversalPartOfSpeech.VERB, "root", None
            elif occurrence.text == SUBJECT:
                part, relation, head = UniversalPartOfSpeech.PROPER_NOUN, "nsubj", verb_id
            elif occurrence.text == OBJECT:
                part, relation, head = UniversalPartOfSpeech.PROPER_NOUN, "obj", verb_id
            else:
                part, relation, head = UniversalPartOfSpeech.PROPER_NOUN, "dep", verb_id
            tokens.append(
                LinguisticToken(
                    token_id=token_id,
                    sentence_id="s1",
                    text=occurrence.text,
                    start=occurrence.start,
                    end=occurrence.end,
                    lemma=occurrence.text.casefold(),
                    part_of_speech=part,
                    dependency_relation=relation,
                    head_token_id=head,
                )
            )
        return LinguisticAnalysis(
            source_text_sha256=hashlib.sha256(request.source_text.encode()).hexdigest(),
            producer_id="isc01-analyzer",
            model_id="isc01-analyzer-model",
            model_version="1",
            resource_identity="e" * 64,
            tokens=tuple(tokens),
        )


def _install_fixtures(monkeypatch: pytest.MonkeyPatch) -> None:
    from kotekomi_application import ModelTaskResponse
    from kotekomi_pipelines.hybrid_document_ingestion import _RuntimeResources
    from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

    analyzer = _ChosenAnalyzer()
    monkeypatch.setattr(_RuntimeResources, "linguistic_analyzer", property(lambda self: analyzer))
    original = FixtureModelTaskRuntime.run_model_task

    def patched(self: Any, task: Any) -> ModelTaskResponse:
        response = original(self, task)
        schema = task.execution_spec.schema_id
        rendered = task.rendered_input
        chosen: bytes | None = None
        if schema == "event_verb_role_text_v1" and VERB.encode() in rendered:
            chosen = b"E"
        elif schema == "event_binary_semantic_text_v1" and b"standing similarity" in rendered:
            chosen = b"N"
        elif schema == "event_binary_semantic_text_v1":
            chosen = b"Y"
        if chosen is None:
            return response
        return ModelTaskResponse(raw_output=chosen, execution_receipt=response.execution_receipt)

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", patched)


def _config(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    config_path = root / "kotekomi.toml"
    config_path.write_text(
        f'ledger_path = "{(root / "state" / "kotekomi.db").as_posix()}"\n'
        f'archive_path = "{(root / "state" / "archive").as_posix()}"\n'
        'runtime_profile = "fixture"\n'
        "[processing]\n"
        'representation_policy_version = "deposited-source-v1"\n',
        encoding="utf-8",
    )
    return config_path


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
        from kotekomi_adapters.extraction_view.execution import _EVENT_ADAPTER
        from kotekomi_application.ingestion_execution import TextEvent

        return [
            (event.text, event.is_error)
            for event in map(_EVENT_ADAPTER.validate_json, self.frames)
            if isinstance(event, TextEvent)
        ]

    def error_text(self) -> str:
        return "\n".join(text for text, is_error in self.text_events() if is_error)

    def snapshots(self) -> list[ParagraphSnapshot]:
        from kotekomi_adapters.extraction_view.execution import _EVENT_ADAPTER
        from kotekomi_application.ingestion_execution import ParagraphEvent

        snapshots: list[ParagraphSnapshot] = []
        for frame in self.frames:
            event = _EVENT_ADAPTER.validate_json(frame)
            if isinstance(event, ParagraphEvent):
                snapshots.append(event.snapshot)
        return snapshots


def _run_cli(root: Path) -> int:
    return cli.main(
        ["--config", str(_config(root)), "ingest", str(PDF_FIXTURE), "--url", SOURCE_URL]
    )


def _run_plain_live(root: Path) -> int:
    return live.main(
        [
            "--config",
            str(_config(root)),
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
    root: Path, monkeypatch: pytest.MonkeyPatch, *, run_id: str = "igr_isc01_worker"
) -> _RecordingConnection:
    state = root / "state"
    # Session setup belongs to the spawned worker; in-process it is a no-op shim.
    monkeypatch.setattr(os, "setsid", lambda: None)
    connection = _RecordingConnection()
    run_ingestion_worker(
        IngestionProcessRequest(
            config_path=str(_config(root)),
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


def _archive_hashes(root: Path) -> list[tuple[str, str]]:
    return [
        (path.relative_to(root).as_posix(), hashlib.sha256(path.read_bytes()).hexdigest())
        for path in sorted(root.rglob("*"))
        if path.is_file()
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
def fresh_interface_states(tmp_path_factory: pytest.TempPathFactory) -> Path:
    root = tmp_path_factory.mktemp("fresh-interface-parity")
    with pytest.MonkeyPatch.context() as monkeypatch:
        _install_fixtures(monkeypatch)
        assert _run_cli(root / "cli") == 0, "batch CLI ingestion failed"
        assert _run_plain_live(root / "plain") == 0, "plain live ingestion failed"
        assert _run_worker(root / "worker", monkeypatch).code() == 0, "Textual worker failed"
    return root


@pytest.fixture
def fresh_interface_root(tmp_path: Path, fresh_interface_states: Path) -> Path:
    """Give each comparison its own Ledger and Archive from the three fresh runs."""
    for name in ("cli", "plain", "worker"):
        shutil.copytree(fresh_interface_states / name / "state", tmp_path / name / "state")
    return tmp_path


def test_ingestion_extraction_is_interface_independent(fresh_interface_root: Path) -> None:
    baseline = _extraction_outcomes(fresh_interface_root / "cli")
    assert any(labels for _, labels in baseline), "batch CLI must realize an Event"
    for name in ("plain", "worker"):
        assert _extraction_outcomes(fresh_interface_root / name) == baseline, name


def test_all_fresh_interfaces_persist_the_same_composition_outcomes(
    fresh_interface_root: Path,
) -> None:
    """ISC-01-A/B: presentation mode must not change persisted composition."""
    baseline = _composition_outcomes(fresh_interface_root / "worker")
    assert baseline, "the Textual worker already persists composition outcomes"
    for name in ("cli", "plain"):
        assert _composition_outcomes(fresh_interface_root / name) == baseline, name


def test_live_session_receives_final_composition_outcomes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """ISC-01-C: the live screen sees final outcomes without reopening replay."""
    _install_fixtures(monkeypatch)
    connection = _run_worker(tmp_path / "worker", monkeypatch)

    event_snapshots = [s for s in connection.snapshots() if s.profile.events]
    assert event_snapshots, "the chosen paragraph must realize an Event"
    latest = event_snapshots[-1]
    assert latest.profile.composition, (
        "the last published snapshot for an Event paragraph must carry composition outcomes"
    )
    statuses = {annotation.status for annotation in latest.profile.composition}
    assert statuses <= {"held", "composed"}


def test_post_capture_composition_failure_is_a_typed_terminal_fact(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A Composition exception after capture preserves the run and the exit code."""
    from kotekomi_pipelines import ingestion_workflow

    _install_fixtures(monkeypatch)
    monkeypatch.setattr(ingestion_workflow, "compose_ingested_run", _raise_composition_outage)
    connection = _run_worker(tmp_path / "worker", monkeypatch)
    state = tmp_path / "worker" / "state"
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
        "composition_outcomes": _composition_outcomes(tmp_path / "worker"),
    }
    assert connection.code() == 0
    assert "Composition pass failed: fixture composition outage" in connection.error_text()
    assert _ingestion_run_ids(state / "kotekomi.db") == ["igr_isc01_worker"]
    assert paragraphs and all(item.status == "complete" for item in paragraphs)
    assert _composition_outcomes(tmp_path / "worker") == []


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
    from kotekomi_application.inspection_session import InspectionSession
    from kotekomi_pipelines import ingestion_workflow

    def fail_refresh(_session: InspectionSession) -> None:
        raise ValueError("fixture readback failure")

    _install_fixtures(monkeypatch)
    monkeypatch.setattr(ingestion_workflow, "compose_ingested_run", _raise_composition_outage)
    monkeypatch.setattr(InspectionSession, "refresh_composition", fail_refresh)
    connection = _run_worker(tmp_path / "worker", monkeypatch)
    terminal = json.loads(connection.frames[-1])

    assert terminal["code"] == 0
    assert terminal["composition_failure"]["diagnostic"] == "fixture composition outage"
    assert "Composition pass failed: fixture composition outage" in connection.error_text()
    assert "fixture readback failure" not in connection.error_text()
    assert any(
        "Composition readback failed: fixture readback failure" in text
        for text, is_error in connection.text_events()
        if not is_error
    )


def test_stored_replay_starts_no_ingestion(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    """ISC-01-D: stored replay stays read-only and starts no ingestion."""
    from packages.pipelines.tests.test_ipi_production_promotion import _seed_capture
    from packages.pipelines.tests.test_operator_journey import Journey

    journey = Journey(tmp_path)
    _seed_capture(journey)
    before = sorted(journey.state.rglob("*"))

    assert live.main(["--state-root", str(journey.state), "--plain"]) == 0

    assert "└─ Mention" in capsys.readouterr().out
    assert sorted(journey.state.rglob("*")) == before
    assert _ingestion_run_ids(journey.ledger) == [journey.run_id]


def _ingestion_run_ids(ledger_path: Path) -> list[str]:
    from kotekomi_adapters import sqlite_ledger_transaction

    with sqlite_ledger_transaction(ledger_path) as repository:
        return sorted(run.id for run in repository.list_ingestion_runs())


def test_failure_reports_on_the_error_stream_only(tmp_path: Path) -> None:
    """Characterization: a missing source reports on the error stream."""
    out, err = io.StringIO(), io.StringIO()
    code = cli.ingest_user_file(
        config_path=_config(tmp_path),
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
    from kotekomi_application.ingestion_execution import CompositionFailure, FinishedEvent

    with pytest.raises(ValueError):
        FinishedEvent(
            code=1,
            composition_failure=CompositionFailure(
                ingestion_run_id="igr_isc01_worker",
                diagnostic="fixture composition outage",
            ),
        )


def test_reused_event_reports_the_newer_saved_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A run's Event is read from the current Event-keyed store, not its attempt."""
    from kotekomi_pipelines.ingestion_composition_inspection import (
        InspectCompositionOutcomesInput,
        inspect_composition_outcomes,
    )

    _install_fixtures(monkeypatch)
    root = tmp_path / "reuse"
    first = _run_worker(root, monkeypatch)
    second = _run_worker(root, monkeypatch, run_id="igr_isc01_second")
    state = root / "state"
    assert first.code() == second.code() == 0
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


def test_composition_inspection_reopens_a_failed_run_without_writes(tmp_path: Path) -> None:
    """A retained post-capture failure is inspectable with no analyzer or writes."""
    from kotekomi_pipelines import ingestion_workflow
    from kotekomi_pipelines.ingestion_composition_inspection import (
        InspectCompositionOutcomesInput,
        inspect_composition_outcomes,
    )

    worker_patch = pytest.MonkeyPatch()
    try:
        _install_fixtures(worker_patch)
        worker_patch.setattr(ingestion_workflow, "compose_ingested_run", _raise_composition_outage)
        connection = _run_worker(tmp_path / "worker", worker_patch)
    finally:
        worker_patch.undo()

    state = tmp_path / "worker" / "state"
    assert json.loads(connection.frames[-1])["composition_failure"]["diagnostic"] == (
        "fixture composition outage"
    )
    paragraphs = load_paragraph_inputs(state / "kotekomi.db", state / "archive")
    expected = {
        (event.event_id, paragraph.ordinal + 1)
        for paragraph in paragraphs
        for event in _profile(paragraph).events
    }
    assert expected
    run_ids_before = _ingestion_run_ids(state / "kotekomi.db")
    archive_before = _archive_hashes(state / "archive")
    ledger_before = hashlib.sha256((state / "kotekomi.db").read_bytes()).hexdigest()
    outcomes_before = _composition_outcomes(tmp_path / "worker")
    assert outcomes_before == []

    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        code = cli.main(
            [
                "--config",
                str(_config(tmp_path / "worker")),
                "ingestions",
                "composition",
                "igr_isc01_worker",
                "--format",
                "json",
            ]
        )
    assert (code, err.getvalue()) == (0, "")
    payload = json.loads(out.getvalue())
    assert payload["total_events"] == len(expected)
    assert payload["counts"] == {
        "composed": 0,
        "held": 0,
        "missing": len(expected),
        "invalid": 0,
    }
    result = inspect_composition_outcomes(
        InspectCompositionOutcomesInput(
            ledger_path=state / "kotekomi.db",
            archive_path=state / "archive",
            ingestion_run_id="igr_isc01_worker",
        )
    )
    assert {(row.event_id, row.paragraphs) for row in result.rows} == {
        (event_id, (paragraph,)) for event_id, paragraph in expected
    }

    assert _ingestion_run_ids(state / "kotekomi.db") == run_ids_before
    assert _archive_hashes(state / "archive") == archive_before
    assert hashlib.sha256((state / "kotekomi.db").read_bytes()).hexdigest() == ledger_before
    assert _composition_outcomes(tmp_path / "worker") == outcomes_before
