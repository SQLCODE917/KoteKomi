"""The source-exact later quotation through the real operator review and ledger."""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
import json
import sqlite3
import subprocess
import sys
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from kotekomi_adapters import LocalArchiveStore, sqlite_ledger_transaction
from kotekomi_adapters.docling_pdf_parser import DoclingPdfParserConfig
from kotekomi_application import (
    EventCompositionStatus,
    EventConstructionReviewError,
    EventReviewPacket,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticToken,
    ModelTaskRequest,
    ModelTaskResponse,
    PdfParseInput,
    PdfParseResult,
    ReviewProposedChangeInput,
    UniversalPartOfSpeech,
    decontextualization_composition,
    edit_proposed_change,
    read_briefing_citation_registry,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.graph_patch_review import ReviewPatch, ReviewPatchBoard, ReviewPatchMember
from kotekomi_application.graph_patch_review_commit import (
    ReviewPatchCommitInput,
    ReviewPatchDecisionReceipt,
)
from kotekomi_application.graph_patch_review_plan import ReviewPatchPlan
from kotekomi_application.mention_proposer import MentionProposalBatch, MentionProposalInput
from kotekomi_application.proposed_change_review import (
    approve_proposed_change,
    reject_proposed_change,
)
from kotekomi_application.quoted_subject_review import QuotedSubjectDecision
from kotekomi_domain import (
    Actor,
    Assertion,
    AttributionBasis,
    Briefing,
    EventConstructionReview,
    EvidenceTarget,
    IdentityOccurrence,
    IdentityOccurrenceKind,
    Organization,
    ProposedChange,
    ProvenanceActivity,
    RepresentationAnalyzability,
    ReviewStatus,
    SourceAuthority,
)
from kotekomi_pipelines import cli, ingestion_workflow
from kotekomi_pipelines.event_review_workflow import record_review_decision
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureMentionProposer
from kotekomi_pipelines.ingestion_token_artifact import (
    load_ingestion_token_artifact,
    write_ingestion_token_artifact,
)
from kotekomi_pipelines.ingestion_workflow import run_ingestion_workflow

from packages.adapters.tests.test_pdf_production_path import (
    FixturePdfParser,
    _representation_bundle,
)
from packages.application.tests import test_continued_quoted_statement as build
from packages.application.tests import test_quoted_collaboration_statement as collaboration
from packages.application.tests import test_quoted_plan_description as plan
from packages.pipelines.tests.support.operator_journey_fixtures import (
    PDF_FIXTURE,
    ChosenAnalyzer,
    install_ingestion_fixtures,
    named_mentions,
)
from packages.pipelines.tests.test_operator_journey import NOW, Journey


@dataclass(frozen=True)
class Quotation:
    source: str
    tokens: tuple[EventEntityLinguisticToken, ...]
    trigger: str
    subject: str
    relation_text: str
    relation_label: str
    predicate: str
    complement: str


class QuotationAnalyzer(ChosenAnalyzer):
    """Fixed dependencies for the same source used by the Application regression."""

    def __init__(self, case: Quotation, *, reviewed_surfaces: tuple[str, ...] = ()) -> None:
        super().__init__()
        self.case = case
        assert all(len(source) == len(case.source) for source in reviewed_surfaces)
        self.reviewed_surfaces = (case.source, *reviewed_surfaces)

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
        # Each complete reviewed surface has the same token geometry. The
        # captured request must select one exact occurrence at one offset.
        offsets = {
            offset
            for surface in self.reviewed_surfaces
            for offset in (surface.find(request.source_text), surface.rfind(request.source_text))
            if offset >= 0
        }
        if len(offsets) != 1:
            return super().analyze(request)
        (offset,) = offsets
        tokens = tuple(
            token
            for token in self.case.tokens
            if offset <= token.start < token.end <= offset + len(request.source_text)
        )
        if not tokens:
            return super().analyze(request)
        ids = {t.token_id: f"t{i}" for i, t in enumerate(tokens, 1)}
        sentences = {
            sentence: f"s{i}"
            for i, sentence in enumerate(dict.fromkeys(t.sentence_id for t in tokens), 1)
        }
        return LinguisticAnalysis(
            hashlib.sha256(request.source_text.encode()).hexdigest(),
            "quotation-fixture",
            "quotation-fixture",
            "1",
            "f" * 64,
            tuple(
                LinguisticToken(
                    token_id=ids[t.token_id],
                    sentence_id=sentences[t.sentence_id],
                    text=request.source_text[t.start - offset : t.end - offset],
                    start=t.start - offset,
                    end=t.end - offset,
                    lemma=t.lemma,
                    part_of_speech=UniversalPartOfSpeech(t.part_of_speech),
                    dependency_relation=t.dependency_relation,
                    head_token_id=ids.get(t.head_token_id) if t.head_token_id else None,
                )
                for t in tokens
            ),
        )


class QuotationPdfParser(FixturePdfParser):
    """Supply the captured paragraph at the PDF adapter port."""

    def __init__(self, source: str, paragraph_texts: tuple[str, ...] | None = None) -> None:
        super().__init__()
        self.source = source
        self.paragraph_texts = paragraph_texts

    def parse(self, parse_input: PdfParseInput) -> PdfParseResult:
        return replace(
            super().parse(parse_input),
            representation_bundle=_representation_bundle(
                parse_input,
                analyzability=RepresentationAnalyzability.ACCEPTABLE,
                document_id=parse_input.document.id,
                text=self.source,
                paragraph_texts=self.paragraph_texts,
            ),
        )


def test_review_ui_shutdown_bounds_incomplete_header_trickle(tmp_path: Path) -> None:
    from socket import create_connection
    from threading import Event, Thread

    from kotekomi_application.graph_patch_review_commands import ReviewPatchCommandService
    from kotekomi_pipelines.review_ui.http import ReviewUiServer

    def forbidden_session(write: bool):
        pytest.fail("Incomplete HTTP header reached the review transaction.")

    service = ReviewPatchCommandService(forbidden_session, LocalArchiveStore(tmp_path / "archive"))
    server = ReviewUiServer(service, "test-run", "test-reviewer", read_timeout_seconds=0.2)
    listener = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
    listener.start()
    stop = Event()
    closed = Event()
    sender: Thread | None = None
    closer: Thread | None = None
    try:
        with create_connection(("127.0.0.1", server.server_port), timeout=2) as client:
            client.sendall(b"POST /api/commit HTTP/1.1\r\nX-Incomplete: ")

            def trickle() -> None:
                while not stop.wait(0.04):
                    try:
                        client.sendall(b"x")
                    except OSError:
                        return

            def close_server() -> None:
                server.shutdown()
                server.server_close()
                closed.set()

            sender = Thread(target=trickle)
            sender.start()
            # Let bytes arrive more often than the per-read inactivity timeout.
            assert not stop.wait(0.12)
            closer = Thread(target=close_server)
            closer.start()
            assert closed.wait(0.65), "Trickled incomplete header prevented owned server exit."
    finally:
        stop.set()
        if sender is not None:
            sender.join(timeout=2)
        if closer is None:
            server.shutdown()
            server.server_close()
        else:
            closer.join(timeout=2)
        listener.join(timeout=2)
    assert sender is not None and closer is not None
    assert not any(worker.is_alive() for worker in (sender, closer, listener))
    assert server.first_unexpected_failure is None


def _assert_review_ui_transport(
    config: Path,
    db: Path,
    archive_path: Path,
    preview: ReviewPatchPlan,
    revised: ReviewPatchPlan,
    foreign_reviewer_plan: ReviewPatchPlan,
    decision: ReviewPatchCommitInput,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from http.client import HTTPConnection
    from socket import create_connection
    from threading import Thread

    from kotekomi_application import graph_patch_review_commands as commands
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommitCommandInput,
        ReviewPatchEditCommandInput,
        ReviewPatchWorkspaceInput,
    )
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service
    from kotekomi_pipelines.review_ui.http import (
        MAX_REVIEW_BODY_BYTES,
        ReviewUiServer,
        ReviewUiWorkspace,
    )

    service = create_review_patch_command_service(
        load_config(config_path=config, ledger_path_override=db, archive_path_override=archive_path)
    )
    expected = service.workspace(
        ReviewPatchWorkspaceInput(
            ingestion_run_id=preview.request.ingestion_run_id, patch_id=preview.request.patch_id
        )
    )
    before = hashlib.sha256(db.read_bytes()).hexdigest()
    calls = 0
    from kotekomi_application.graph_patch_review import read_verified_review_source

    real_board = read_verified_review_source

    def count_board(*args: Any, **kwargs: Any):
        nonlocal calls
        calls += 1
        return real_board(*args, **kwargs)

    with ReviewUiServer(
        service,
        preview.request.ingestion_run_id,
        preview.request.reviewer,
        read_timeout_seconds=0.25,
    ) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": 0.01})
        thread.start()
        try:
            headers = {
                "Origin": server.origin,
                "X-KoteKomi-Review-Session": server.session_nonce,
                "Content-Type": "application/json",
            }

            def request(
                method: str,
                path: str,
                body: str | None = None,
                overrides: dict[str, str] | None = None,
            ):
                connection = HTTPConnection("127.0.0.1", server.server_port, timeout=20)
                try:
                    supplied = (
                        {**headers, **(overrides or {})} if method == "POST" else (overrides or {})
                    )
                    connection.request(method, path, body=body, headers=supplied)
                    response = connection.getresponse()
                    return response.status, dict(response.getheaders()), response.read()
                finally:
                    connection.close()

            status, response_headers, page = request("GET", "/")
            assert status == 200 and server.session_nonce.encode() in page
            assert response_headers["Cache-Control"] == "no-store"
            assert "frame-ancestors 'none'" in response_headers["Content-Security-Policy"]
            assert request("GET", "/app.js")[0] == 200
            assert request("GET", "/app.css")[0] == 200
            assert b'id="source-pane"' in page and b'id="graph-diff"' in page
            assert b'id="prepare"' in page and b'id="approve"' in page
            assert request("GET", "/../ledger.db")[0] == 404
            assert request("GET", "/", overrides={"Host": "evil.example"})[0] == 403
            assert (
                request("POST", "/api/workspace", "{}", {"Origin": "https://evil.example"})[0]
                == 403
            )
            assert (
                request("POST", "/api/workspace", "{}", {"X-KoteKomi-Review-Session": "wrong"})[0]
                == 403
            )
            assert request("POST", "/api/workspace", "{}", {"Content-Type": "text/plain"})[0] == 415
            assert request("POST", "/api/workspace", '{"patch_id":null,"patch_id":null}')[0] == 400
            assert request("POST", "/api/workspace", '{"ingestion_run_id":"foreign"}')[0] == 400
            assert (
                request(
                    "POST",
                    "/api/workspace",
                    "{}",
                    {"Content-Length": str(MAX_REVIEW_BODY_BYTES + 1)},
                )[0]
                == 413
            )
            assert request("POST", "/api/workspace", '{"patch_id":1e999}')[0] == 400
            # Reject a duplicate framing header before consuming its body.
            with create_connection(("127.0.0.1", server.server_port), timeout=3) as duplicate:
                duplicate.sendall(
                    (
                        "POST /api/workspace HTTP/1.1\r\n"
                        f"Host: {server.expected_host}\r\nOrigin: {server.origin}\r\n"
                        f"X-KoteKomi-Review-Session: {server.session_nonce}\r\n"
                        "Content-Type: application/json\r\nContent-Length: 2\r\n"
                        "Content-Length: 2\r\n\r\n{}"
                    ).encode()
                )
                with duplicate.makefile("rb") as response:
                    assert b"400" in response.readline()
            # Missing session token cannot use a valid local origin.
            missing = HTTPConnection("127.0.0.1", server.server_port, timeout=3)
            try:
                missing.request(
                    "POST",
                    "/api/workspace",
                    body="{}",
                    headers={
                        "Origin": server.origin,
                        "Content-Type": "application/json",
                    },
                )
                assert missing.getresponse().status == 403
            finally:
                missing.close()
            # The body deadline includes a deliberately incomplete request.
            with create_connection(("127.0.0.1", server.server_port), timeout=3) as slow:
                slow.sendall(
                    (
                        "POST /api/workspace HTTP/1.1\r\n"
                        f"Host: {server.expected_host}\r\nOrigin: {server.origin}\r\n"
                        f"X-KoteKomi-Review-Session: {server.session_nonce}\r\n"
                        "Content-Type: application/json\r\nContent-Length: 10\r\n\r\n{"
                    ).encode()
                )
                assert b"408" in slow.recv(4096).split(b"\r\n", 1)[0]
            from collections import Counter

            from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository

            bundle_materializations: Counter[str] = Counter()
            quality_reports = SQLiteLedgerRepository.list_parse_quality_reports_for_representation

            def count_bundle_materialization(repository: SQLiteLedgerRepository, record_id: str):
                bundle_materializations[record_id] += 1
                return quality_reports(repository, record_id)

            with monkeypatch.context() as trace:
                trace.setattr(commands, "read_verified_review_source", count_board)
                trace.setattr(
                    SQLiteLedgerRepository,
                    "list_parse_quality_reports_for_representation",
                    count_bundle_materialization,
                )
                status, _, body = request(
                    "POST", "/api/workspace", json.dumps({"patch_id": preview.request.patch_id})
                )
            assert status == 200 and calls == 1
            assert ReviewUiWorkspace.model_validate_json(body).workspace == expected
            assert bundle_materializations and set(bundle_materializations.values()) == {1}
            original_receipt = LocalArchiveStore.read_hybrid_paragraph_receipt

            def tampered_receipt(store: LocalArchiveStore, receipt_id: str) -> bytes:
                return original_receipt(store, receipt_id) + b" "

            def missing_receipt(store: LocalArchiveStore, receipt_id: str) -> bytes:
                raise FileNotFoundError(receipt_id)

            for reader, expected_status in ((tampered_receipt, 409), (missing_receipt, 503)):
                with monkeypatch.context() as fault:
                    fault.setattr(LocalArchiveStore, "read_hybrid_paragraph_receipt", reader)
                    assert request("POST", "/api/workspace", "{}")[0] == expected_status
            assert hashlib.sha256(db.read_bytes()).hexdigest() == before
            off_scope = preview.request.model_copy(update={"ingestion_run_id": "igr_foreign"})
            assert request("POST", "/api/plan", off_scope.model_dump_json())[0] == 403

            def unexpected_failure(*args: Any, **kwargs: Any):
                raise RuntimeError("private raw diagnostic")

            with monkeypatch.context() as fault:
                fault.setattr(service, "workspace", unexpected_failure)
                status, _, body = request("POST", "/api/workspace", "{}")
            assert status == 500 and b"private raw diagnostic" not in body
            assert server.first_unexpected_failure == "command:RuntimeError"
            from kotekomi_application import document_entity_reconciliation as hp9

            replayed_previews: list[str] = []
            replay_document = hp9._replay_document_preview

            def count_legacy_replay(preview_id: str, *args: Any, **kwargs: Any):
                replayed_previews.append(preview_id)
                return replay_document(preview_id, *args, **kwargs)

            with monkeypatch.context() as trace:
                trace.setattr(hp9, "_replay_document_preview", count_legacy_replay)
                status, _, body = request("POST", "/api/plan", preview.request.model_dump_json())
            assert status == 200 and ReviewPatchPlan.model_validate_json(body) == preview
            assert not replayed_previews, "Plan replays HP9 parents already verified by its board."
            assert revised.request.edit is not None
            edit_request = ReviewPatchEditCommandInput(
                original_plan=preview, edit=revised.request.edit
            )
            status, _, body = request("POST", "/api/edit", edit_request.model_dump_json())
            assert status == 200 and ReviewPatchPlan.model_validate_json(body) == revised
            assert hashlib.sha256(db.read_bytes()).hexdigest() == before
            wrong_decision = decision.model_copy(
                update={"expected_plan_revision_sha256": foreign_reviewer_plan.revision_sha256}
            )
            foreign = ReviewPatchCommitCommandInput(
                displayed_plan=foreign_reviewer_plan, decision=wrong_decision
            )
            assert request("POST", "/api/commit", foreign.model_dump_json())[0] == 403
            stale = ReviewPatchCommitCommandInput(
                displayed_plan=preview,
                decision=decision.model_copy(update={"expected_plan_revision_sha256": "f" * 64}),
            )
            assert request("POST", "/api/commit", stale.model_dump_json())[0] == 409
            assert hashlib.sha256(db.read_bytes()).hexdigest() == before
            commit = ReviewPatchCommitCommandInput(displayed_plan=preview, decision=decision)
            from kotekomi_application.graph_patch_review import (
                VerifiedAssertionPublication,
                VerifiedReviewSource,
            )
            from kotekomi_application.hybrid_document_orchestration import HybridStageId

            # The ordinary board has already validated the source in this
            # exact transaction when the selected publication check runs.
            # Change a real retained parent file at that boundary, not a
            # fabricated typed stage. Restore it before any later test action.
            verify_pins = VerifiedReviewSource.verify_retained_pins

            def parent_fault(source: VerifiedReviewSource, *, missing: bool) -> None:
                parent = next(
                    p
                    for p in source.retained.parents
                    if any(
                        change.id == preview.selected_proof.parent_proposal_id
                        for change in p.proposed_changes
                    )
                )
                path = archive_path / LocalArchiveStore(archive_path).ingestion_evidence_path(
                    HybridStageId.HP10_STANDING_FACTS.value, parent.id
                )
                original_bytes = path.read_bytes()
                try:
                    if missing:
                        path.unlink()
                    else:
                        path.write_bytes(original_bytes + b" ")
                    verify_pins(source)
                finally:
                    path.write_bytes(original_bytes)

            for remove_parent, expected_status in ((False, 409), (True, 503)):

                def verify_changed_parent(
                    source: VerifiedReviewSource, remove: bool = remove_parent
                ) -> None:
                    parent_fault(source, missing=remove)

                with monkeypatch.context() as fault:
                    fault.setattr(
                        VerifiedReviewSource, "verify_retained_pins", verify_changed_parent
                    )
                    assert (
                        request("POST", "/api/commit", commit.model_dump_json())[0]
                        == expected_status
                    )
                assert hashlib.sha256(db.read_bytes()).hexdigest() == before

            # Reject a spliced typed parent sequence, policy pin, foreign run
            # and selected-proof identity even though the underlying files are
            # all genuine. The exact successful commit remains usable after.
            from collections.abc import Callable

            def reverse_parents(source: VerifiedReviewSource) -> VerifiedReviewSource:
                return replace(
                    source,
                    retained=replace(
                        source.retained, parents=tuple(reversed(source.retained.parents))
                    ),
                )

            def foreign_manifest(source: VerifiedReviewSource) -> VerifiedReviewSource:
                return replace(source, manifest_sha256="f" * 64)

            def foreign_run(source: VerifiedReviewSource) -> VerifiedReviewSource:
                return replace(
                    source, run=source.run.model_copy(update={"source_id": "src_foreign"})
                )

            splices = (reverse_parents, foreign_manifest, foreign_run)
            for splice in splices:

                def verify_spliced(
                    source: VerifiedReviewSource,
                    transform: Callable[[VerifiedReviewSource], VerifiedReviewSource] = splice,
                ) -> None:
                    verify_pins(transform(source))

                with monkeypatch.context() as fault:
                    fault.setattr(VerifiedReviewSource, "verify_retained_pins", verify_spliced)
                    assert request("POST", "/api/commit", commit.model_dump_json())[0] == 409
                assert hashlib.sha256(db.read_bytes()).hexdigest() == before

            original_retained_for = VerifiedAssertionPublication.retained_for

            def wrong_proof(publication: VerifiedAssertionPublication, *args: Any, **kwargs: Any):
                foreign = replace(
                    publication,
                    proof=publication.proof.model_copy(
                        update={"parent_proposal_id": "pcg_foreign"}
                    ),
                )
                return original_retained_for(foreign, *args, **kwargs)

            def wrong_archive(publication: VerifiedAssertionPublication, *args: Any, **kwargs: Any):
                foreign = replace(
                    publication,
                    source=replace(publication.source, archive=LocalArchiveStore(archive_path)),
                )
                return original_retained_for(foreign, *args, **kwargs)

            def wrong_snapshot(
                publication: VerifiedAssertionPublication, *args: Any, **kwargs: Any
            ):
                with sqlite_ledger_transaction(db, create=False) as another:
                    foreign = replace(
                        publication, source=replace(publication.source, ledger=another)
                    )
                    return original_retained_for(foreign, *args, **kwargs)

            for foreign_authority in (wrong_proof, wrong_archive, wrong_snapshot):
                with monkeypatch.context() as fault:
                    fault.setattr(VerifiedAssertionPublication, "retained_for", foreign_authority)
                    assert request("POST", "/api/commit", commit.model_dump_json())[0] == 409
                assert hashlib.sha256(db.read_bytes()).hexdigest() == before
            status, _, body = request("POST", "/api/commit", commit.model_dump_json())
            assert status == 200
            receipt = ReviewPatchDecisionReceipt.model_validate_json(body)
            assert request("POST", "/api/commit", commit.model_dump_json())[2] == body
            assert service.commit(commit) == receipt
        finally:
            server.shutdown()
            thread.join(timeout=5)
            assert not thread.is_alive()


def _assert_atomic_quote_patch_review(
    tmp_path: Path,
    config: Path,
    archive: LocalArchiveStore,
    board: ReviewPatchBoard,
    report_patch: ReviewPatch,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from concurrent.futures import ThreadPoolExecutor
    from shutil import copyfile

    from kotekomi_adapters.sqlite_ledger import SQLiteLedgerRepository
    from kotekomi_application.graph_patch_review_commands import (
        ReviewPatchCommandError,
        ReviewPatchCommitCommandInput,
        ReviewPatchEditCommandInput,
        ReviewPatchNext,
        ReviewPatchQueue,
        ReviewPatchRunInput,
        ReviewPatchShowInput,
        ReviewPatchView,
    )
    from kotekomi_application.graph_patch_review_commit import (
        ReviewPatchCommitInput,
        ReviewPatchDecisionReceipt,
        commit_review_patch,
    )
    from kotekomi_application.graph_patch_review_plan import (
        ReviewPatchPlan,
        ReviewPatchPlanInput,
        plan_review_patch,
    )
    from kotekomi_pipelines.config import load_config
    from kotekomi_pipelines.event_review_workflow import (
        validate_event_proposal_acceptance,
    )
    from kotekomi_pipelines.graph_patch_review_service import create_review_patch_command_service

    original_db = tmp_path / "state/kotekomi.db"
    copy_db = tmp_path / "patch-commit.db"
    rejected_db = tmp_path / "patch-reject.db"
    stale_db = tmp_path / "patch-stale.db"
    edited_db = tmp_path / "patch-edited.db"
    ui_db = tmp_path / "patch-http.db"
    event_rejected_db = tmp_path / "event-rejected-assertion-ready.db"
    unrelated_db = tmp_path / "patch-unrelated.db"
    unrelated_edit_db = tmp_path / "patch-unrelated-edit.db"
    same_head_db = tmp_path / "patch-same-head.db"
    copyfile(original_db, copy_db)
    copyfile(original_db, rejected_db)
    copyfile(original_db, stale_db)
    copyfile(original_db, edited_db)
    copyfile(original_db, unrelated_db)
    copyfile(original_db, unrelated_edit_db)
    copyfile(original_db, same_head_db)
    copyfile(original_db, ui_db)
    copyfile(original_db, event_rejected_db)
    service = create_review_patch_command_service(
        load_config(
            config_path=config,
            ledger_path_override=copy_db,
            archive_path_override=tmp_path / "state/archive",
        )
    )
    view_request = ReviewPatchRunInput(ingestion_run_id=board.ingestion_run_id)
    queue = service.list(view_request)
    assert queue.revision_sha256 == board.revision_sha256
    assert sum(queue.member_counts.values()) == len(board.members)
    show_request = ReviewPatchShowInput(
        ingestion_run_id=board.ingestion_run_id, patch_id=report_patch.id
    )
    view = service.show(show_request)
    assert view.patch == report_patch
    assert {m.proposal_id for m in view.members} == {
        *report_patch.root_proposal_ids,
        *report_patch.dependency_proposal_ids,
    }
    proof_choice = view.proof_choices[0]
    choices = proof_choice.edit_choices
    assert choices is not None and choices.subject_connection is None
    root = next(m for m in view.members if m.proposal_id == proof_choice.proof_proposal_id)
    from kotekomi_application.graph_patch_review_commands import _source_label_spelling

    def with_source_label(relation: str) -> ReviewPatchMember:
        record = root.proposed_body["record"]
        assert isinstance(record, dict)
        return root.model_copy(
            update={
                "proposed_body": {
                    **root.proposed_body,
                    "record": {**record, "relation_label": relation},
                }
            }
        )

    assert proof_choice.canonical_predicate_suggestion == _source_label_spelling(root)
    assert _source_label_spelling(with_source_label("role assignment")) == "role_assignment"
    assert _source_label_spelling(with_source_label("unmapped / predicate")) is None
    with pytest.raises(ReviewPatchCommandError) as missing:
        service.show(
            ReviewPatchShowInput(ingestion_run_id=board.ingestion_run_id, patch_id="grp_foreign")
        )
    assert missing.value.failure.code == "not_found"
    next_view = service.next(view_request)
    assert next_view.selection == view
    before_views = hashlib.sha256(copy_db.read_bytes()).hexdigest()
    for args, dto, expected in (
        (["--list"], ReviewPatchQueue, queue),
        (["--patch", report_patch.id], ReviewPatchView, view),
        (["--next"], ReviewPatchNext, next_view),
    ):
        assert (
            cli.main(
                [
                    "--config",
                    str(config),
                    "review",
                    "board",
                    "--run",
                    board.ingestion_run_id,
                    "--ledger-path",
                    str(copy_db),
                    "--archive-path",
                    str(tmp_path / "state/archive"),
                    *args,
                ]
            )
            == 0
        )
        assert dto.model_validate_json(capsys.readouterr().out) == expected
    assert hashlib.sha256(copy_db.read_bytes()).hexdigest() == before_views
    with pytest.raises(ValueError, match="exact displayed graph patch"):
        cli.main(
            [
                "--config",
                str(config),
                "review",
                "run-next",
                "--decision",
                "approve",
                "--reviewer",
                "legacy-blind",
                "--canonical-predicate",
                "wrote",
                "--ledger-path",
                str(copy_db),
            ]
        )
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "review",
                "drain",
                "--decision",
                "reject",
                "--reviewer",
                "legacy-blind",
                "--reason",
                "no bulk graph changes",
                "--format",
                "json",
                "--ledger-path",
                str(copy_db),
            ]
        )
        == 0
    )
    drained = json.loads(capsys.readouterr().out)
    assert drained["executed_count"] == 0 and drained["stopped_reason"] == "validation_failed"
    assert hashlib.sha256(copy_db.read_bytes()).hexdigest() == before_views
    request = ReviewPatchPlanInput(
        ingestion_run_id=board.ingestion_run_id,
        patch_id=report_patch.id,
        proof_proposal_id=report_patch.proofs[0].proposal_id,
        expected_revision_sha256=board.revision_sha256,
        reviewer="fixture-patch",
        reviewed_at=NOW,
    )
    with sqlite_ledger_transaction(copy_db, create=False) as copied:
        preview = plan_review_patch(
            request,
            copied,
            archive,
            validate_event_proposal_acceptance(copy_db, tmp_path / "state/archive", copied),
        )
        assert {operation.record_type for operation in preview.operations} == {
            "Actor",
            "Event",
            "Assertion",
        }
        alternative_request = request.model_copy(update={"reviewer": "different reviewer"})
        alternative_preview = plan_review_patch(
            alternative_request,
            copied,
            archive,
            validate_event_proposal_acceptance(copy_db, tmp_path / "state/archive", copied),
        )
        assert alternative_preview.revision_sha256 != preview.revision_sha256
        assert service.plan(request) == preview
        assert preview.operations[-1].accepted_record["relation_label"] == "write"
        assert "predicate" not in preview.operations[-1].accepted_record
        qualified_claim = Assertion.model_validate_json(
            json.dumps(preview.operations[-1].accepted_record)
        )
        assert qualified_claim.relation_text == "wrote"
        qualified_event = next(op for op in preview.operations if op.record_type == "Event")
        qualified_subject = next(op for op in preview.operations if op.record_type == "Actor")
        assert qualified_event.accepted_record["participant_actor_ids"] == [
            qualified_subject.record_id
        ]
        assert qualified_claim.qualified_event_id == qualified_event.record_id
        with pytest.raises(ReviewPatchCommandError) as stale:
            service.plan(request.model_copy(update={"expected_revision_sha256": "f" * 64}))
        assert stale.value.failure.code == "review_conflict"
        from kotekomi_application.graph_patch_review_edits import (
            ReviewLabelEdit,
            ReviewPatchEditInput,
            ReviewSubjectConnectionEdit,
            resolve_review_patch_edits,
        )
        from kotekomi_application.graph_patch_review_plan import preview_review_patch_edit

        event_op = next(op for op in preview.operations if op.record_type == "Event")
        actor_op = next(op for op in preview.operations if op.record_type == "Actor")
        edit = ReviewPatchEditInput(
            base_plan_revision_sha256=preview.revision_sha256,
            reason="human review",
            canonical_predicate="reported",
        )
        connection = ReviewSubjectConnectionEdit(
            event_proposal_id=event_op.proposal_id,
            subject_proposal_id=actor_op.proposal_id,
            present=True,
        )
        validator = validate_event_proposal_acceptance(copy_db, tmp_path / "state/archive", copied)
        revised = preview_review_patch_edit(preview, edit, copied, archive, validator)
        mapped = plan_review_patch(
            request.model_copy(update={"canonical_predicate": "wrote"}),
            copied,
            archive,
            validator,
        )
        clear = preview_review_patch_edit(
            mapped,
            ReviewPatchEditInput(
                base_plan_revision_sha256=mapped.revision_sha256,
                reason="Keep the original relation without classification",
                clear_canonical_predicate=True,
            ),
            copied,
            archive,
            validator,
        )
        assert "predicate" not in clear.operations[-1].accepted_record
        assert clear.operations[-1].accepted_record["relation_label"] == "write"
        assert (
            service.edit(ReviewPatchEditCommandInput(original_plan=preview, edit=edit)) == revised
        )
        edited_ops = {op.proposal_id: op for op in revised.operations}
        assert edited_ops[event_op.proposal_id].action == "approve"
        assert edited_ops[event_op.proposal_id].accepted_record["participant_actor_ids"] == [
            actor_op.record_id
        ]
        assert revised.operations[-1].action == "edit"
        assert revised.operations[-1].accepted_record["predicate"] == "reported"
        assert revised.operations[-1].accepted_record["relation_label"] == "write"
        assert revised.operations[0].proposal_id == actor_op.proposal_id
        assert revised.revision_sha256 != preview.revision_sha256
        assert not copied.list_actors() and not copied.list_assertions()
        with pytest.raises(ValueError, match="retained source subject connection"):
            preview_review_patch_edit(
                preview,
                edit.model_copy(
                    update={"subject_connection": connection.model_copy(update={"present": False})}
                ),
                copied,
                archive,
                validator,
            )
        with pytest.raises(ValueError, match="required prerequisite"):
            preview_review_patch_edit(
                preview,
                edit.model_copy(update={"remove_proposal_ids": (actor_op.proposal_id,)}),
                copied,
                archive,
                validator,
            )
        with pytest.raises(ValueError, match="exact source"):
            preview_review_patch_edit(
                preview,
                edit.model_copy(
                    update={
                        "labels": (
                            ReviewLabelEdit(
                                proposal_id=actor_op.proposal_id, name="Invented person"
                            ),
                        )
                    }
                ),
                copied,
                archive,
                validator,
            )
        with pytest.raises(ValueError, match="exact source-qualified Event"):
            preview_review_patch_edit(
                preview,
                edit.model_copy(
                    update={
                        "subject_connection": connection.model_copy(
                            update={"subject_proposal_id": "pcg_foreign"}
                        )
                    }
                ),
                copied,
                archive,
                validator,
            )
        with pytest.raises(ValueError):
            ReviewPatchEditInput.model_validate(
                {**edit.model_dump(), "object_value": "unsupported change"}
            )
        # Removing an optional draft edge is safe; removing one already
        # present in the retained source graph is not this edit's authority.
        selected = {member.proposal_id: member for member in board.members}
        original_bodies = {op.proposal_id: op.accepted_record for op in preview.operations}
        original_bodies[event_op.proposal_id] = {
            **original_bodies[event_op.proposal_id],
            "participant_actor_ids": [actor_op.record_id],
        }
        with pytest.raises(ValueError, match="retained source subject connection"):
            resolve_review_patch_edits(
                edit.model_copy(
                    update={"subject_connection": connection.model_copy(update={"present": False})}
                ),
                preview.selected_proof,
                selected[preview.selected_proof.proposal_id],
                tuple(selected[pid] for pid in preview.selected_proof.dependency_proposal_ids),
                request.canonical_predicate,
                original_bodies,
            )
        prior_proposals = copied.list_proposed_changes()
        prior_activities = copied.list_provenance_activities()
        prior_links = copied.list_assertion_evidence_links()
    decision = ReviewPatchCommitInput(
        patch_id=request.patch_id,
        proof_proposal_id=request.proof_proposal_id,
        expected_board_revision_sha256=request.expected_revision_sha256,
        expected_plan_revision_sha256=preview.revision_sha256,
        decision="approve",
        reason="source reviewed",
    )

    assert (
        cli.main(
            [
                "--config",
                str(config),
                "review",
                "plan",
                "--run",
                request.ingestion_run_id,
                "--patch",
                request.patch_id,
                "--proof",
                request.proof_proposal_id,
                "--revision",
                request.expected_revision_sha256,
                "--reviewer",
                request.reviewer,
                "--reviewed-at",
                request.reviewed_at.isoformat(),
                "--ledger-path",
                str(copy_db),
                "--archive-path",
                str(tmp_path / "state/archive"),
            ]
        )
        == 0
    )
    assert ReviewPatchPlan.model_validate_json(capsys.readouterr().out) == preview

    _assert_review_ui_transport(
        config,
        ui_db,
        tmp_path / "state/archive",
        preview,
        revised,
        alternative_preview,
        decision,
        monkeypatch,
    )

    def execute(
        db: Path, selected: ReviewPatchCommitInput, shown: ReviewPatchPlan = preview
    ) -> ReviewPatchDecisionReceipt:
        with sqlite_ledger_transaction(db, create=False, immediate=True) as copied:
            return commit_review_patch(
                selected,
                shown,
                copied,
                archive,
                validate_event_proposal_acceptance(db, tmp_path / "state/archive", copied),
            )

    def advance_unrelated(db: Path, *, approve: bool) -> None:
        with sqlite_ledger_transaction(db, create=False, immediate=True) as copied:
            if approve:
                # Separate synthetic pending record, not a forged member of
                # this source-qualified HP9 plan. Ordinary single-item approval
                # establishes the unrelated accepted graph change.
                independent = ProposedChange(
                    id="pcg_independent_rebase_fixture",
                    proposed_json={
                        "record_type": "Organization",
                        "stable_label": "org_independent_rebase_fixture",
                        "record": {
                            "id": "org_independent_rebase_fixture",
                            "name": "Independent review fixture",
                        },
                    },
                )
                copied.save_proposed_change(independent)
                approve_proposed_change(
                    ReviewProposedChangeInput(independent.id, "independent reviewer", NOW), copied
                )
            else:
                reject_proposed_change(
                    ReviewProposedChangeInput(
                        request.proof_proposal_id, "independent reviewer", NOW
                    ),
                    copied,
                )

    advance_unrelated(unrelated_db, approve=True)
    # A content-addressed displayed plan whose real acceptance read/absence
    # differs cannot be rebased merely because the accepted head changed.
    required_absence = next(
        read for read in preview.read_preconditions if read.value_sha256 is None
    )
    different_reads = tuple(
        read.model_copy(update={"value_sha256": "f" * 64}) if read == required_absence else read
        for read in preview.read_preconditions
    )
    changed_read_plan = ReviewPatchPlan.model_validate_json(
        preview.model_copy(
            update={"revision_sha256": "", "read_preconditions": different_reads}
        ).model_dump_json()
    )
    changed_read_decision = decision.model_copy(
        update={"expected_plan_revision_sha256": changed_read_plan.revision_sha256}
    )
    with pytest.raises(ValueError, match="selected proof, operations or reads changed"):
        execute(unrelated_db, changed_read_decision, changed_read_plan)
    rebased = execute(unrelated_db, decision)
    assert rebased.rebase is not None
    assert rebased.rebase.reviewed_head_sha256 == preview.current_head_sha256
    assert rebased.rebase.verified_plan_revision_sha256 != preview.revision_sha256
    assert rebased.review_request == preview.request
    assert execute(unrelated_db, decision) == rebased
    advance_unrelated(unrelated_edit_db, approve=True)
    edited_rebase_decision = decision.model_copy(
        update={"expected_plan_revision_sha256": revised.revision_sha256}
    )
    assert revised.request.edit is not None
    changed_intent = revised.request.edit.model_copy(
        update={"canonical_predicate": "different_mapping"}
    )
    changed_edit_plan = ReviewPatchPlan.model_validate_json(
        revised.model_copy(
            update={
                "revision_sha256": "",
                "request": revised.request.model_copy(update={"edit": changed_intent}),
            }
        ).model_dump_json()
    )
    with pytest.raises(ValueError, match="selected proof, operations or reads changed"):
        execute(
            unrelated_edit_db,
            edited_rebase_decision.model_copy(
                update={"expected_plan_revision_sha256": changed_edit_plan.revision_sha256}
            ),
            changed_edit_plan,
        )
    rebased_edit = execute(unrelated_edit_db, edited_rebase_decision, revised)
    assert rebased_edit.rebase is not None and rebased_edit.rebase.verified_request.edit is not None
    assert rebased_edit.review_request == revised.request
    assert (
        rebased_edit.rebase.verified_request.edit.base_plan_revision_sha256
        != edit.base_plan_revision_sha256
    )
    assert execute(unrelated_edit_db, edited_rebase_decision, revised) == rebased_edit
    advance_unrelated(same_head_db, approve=False)
    with pytest.raises(ValueError, match="revision is stale"):
        execute(same_head_db, decision)
    with sqlite_ledger_transaction(same_head_db, create=False) as copied:
        assert not copied.list_assertions() and not copied.list_review_patch_decision_receipts()

    previous_accept = SQLiteLedgerRepository.commit_reviewed_assertion_acceptance

    def fail_last(copied: SQLiteLedgerRepository, **kwargs: Any) -> None:
        assert copied.list_actors() and copied.list_events()
        previous_accept(copied, **kwargs)
        raise RuntimeError("fault after final Assertion write")

    with monkeypatch.context() as failing:
        failing.setattr(SQLiteLedgerRepository, "commit_reviewed_assertion_acceptance", fail_last)
        with pytest.raises(RuntimeError, match="fault after final"):
            execute(copy_db, decision)
    with sqlite_ledger_transaction(copy_db, create=False) as copied:
        assert copied.list_proposed_changes() == prior_proposals
        assert copied.list_provenance_activities() == prior_activities
        assert copied.list_assertion_evidence_links() == prior_links
        assert (
            not copied.list_actors() and not copied.list_events() and not copied.list_assertions()
        )
        assert not copied.list_review_patch_decision_receipts()
    previous_receipt = SQLiteLedgerRepository.save_review_patch_decision_receipt

    def fail_receipt(copied: SQLiteLedgerRepository, value: ReviewPatchDecisionReceipt) -> None:
        previous_receipt(copied, value)
        assert copied.list_review_patch_decision_receipts() == (value,)
        raise RuntimeError("fault after receipt write")

    with monkeypatch.context() as failing:
        failing.setattr(SQLiteLedgerRepository, "save_review_patch_decision_receipt", fail_receipt)
        with pytest.raises(RuntimeError, match="fault after receipt"):
            execute(copy_db, decision)
    with sqlite_ledger_transaction(copy_db, create=False) as copied:
        assert copied.list_proposed_changes() == prior_proposals
        assert copied.list_provenance_activities() == prior_activities
        assert copied.list_assertion_evidence_links() == prior_links
        assert (
            not copied.list_actors() and not copied.list_events() and not copied.list_assertions()
        )
        assert not copied.list_review_patch_decision_receipts()

    # A real independent prior approval changes the board. The
    # old patch revision cannot apply even if the prerequisite is now accepted.
    dep = next(op for op in preview.operations if op.record_type == "Actor")
    with sqlite_ledger_transaction(stale_db, create=False, immediate=True) as copied:
        approve_proposed_change(
            ReviewProposedChangeInput(dep.proposal_id, "earlier reviewer", NOW), copied
        )
        before_stale = copied.list_proposed_changes()
        before_stale_provenance = copied.list_provenance_activities()
    with pytest.raises(ValueError, match="revision is stale"):
        execute(stale_db, decision)
    with sqlite_ledger_transaction(stale_db, create=False) as copied:
        assert copied.list_proposed_changes() == before_stale
        assert copied.list_provenance_activities() == before_stale_provenance
        assert (
            len(copied.list_actors()) == 1
            and not copied.list_events()
            and not copied.list_assertions()
        )
        assert not copied.list_review_patch_decision_receipts()
        with pytest.raises(ValueError, match="revision is stale"):
            preview_review_patch_edit(
                preview,
                edit,
                copied,
                archive,
                validate_event_proposal_acceptance(stale_db, tmp_path / "state/archive", copied),
            )

    # Two separately opened SQLite writer transactions receive
    # precisely the same receipt, never duplicate the decision.
    with ThreadPoolExecutor(max_workers=2) as pool:
        first_commit = pool.submit(execute, copy_db, decision)
        second_commit = pool.submit(execute, copy_db, decision)
        receipt = first_commit.result()
        assert second_commit.result() == receipt
    assert execute(copy_db, decision) == receipt
    plan_path = tmp_path / "reviewed-plan.json"
    plan_path.write_text(preview.model_dump_json(), encoding="utf-8")

    def cli_decision(
        db: Path, selected: ReviewPatchCommitInput, shown_path: Path = plan_path
    ) -> ReviewPatchDecisionReceipt:
        argv = [
            "--config",
            str(config),
            "review",
            "commit",
            "--plan",
            str(shown_path),
            "--patch",
            selected.patch_id,
            "--proof",
            selected.proof_proposal_id,
            "--revision",
            selected.expected_board_revision_sha256,
            "--plan-revision",
            selected.expected_plan_revision_sha256,
            "--decision",
            selected.decision,
            "--ledger-path",
            str(db),
            "--archive-path",
            str(tmp_path / "state/archive"),
        ]
        if selected.reason is not None:
            argv.extend(("--reason", selected.reason))
        assert cli.main(argv) == 0
        return ReviewPatchDecisionReceipt.model_validate_json(capsys.readouterr().out)

    assert cli_decision(copy_db, decision) == receipt
    assert (
        service.commit(ReviewPatchCommitCommandInput(displayed_plan=preview, decision=decision))
        == receipt
    )
    edit_path = tmp_path / "human-edit.json"
    edit_path.write_text(edit.model_dump_json(), encoding="utf-8")
    edited_before = hashlib.sha256(edited_db.read_bytes()).hexdigest()
    assert (
        cli.main(
            [
                "--config",
                str(config),
                "review",
                "edit-plan",
                "--plan",
                str(plan_path),
                "--edit",
                str(edit_path),
                "--ledger-path",
                str(edited_db),
                "--archive-path",
                str(tmp_path / "state/archive"),
            ]
        )
        == 0
    )
    assert ReviewPatchPlan.model_validate_json(capsys.readouterr().out) == revised
    assert hashlib.sha256(edited_db.read_bytes()).hexdigest() == edited_before
    revised_path = tmp_path / "revised-plan.json"
    revised_path.write_text(revised.model_dump_json(), encoding="utf-8")
    edit_decision = decision.model_copy(
        update={"expected_plan_revision_sha256": revised.revision_sha256}
    )
    with monkeypatch.context() as failing:
        failing.setattr(SQLiteLedgerRepository, "commit_reviewed_assertion_acceptance", fail_last)
        with pytest.raises(RuntimeError, match="fault after final"):
            execute(edited_db, edit_decision, revised)
    with sqlite_ledger_transaction(edited_db, create=False) as copied:
        assert copied.list_proposed_changes() == prior_proposals
        assert copied.list_provenance_activities() == prior_activities
        assert copied.list_assertion_evidence_links() == prior_links
        assert (
            not copied.list_actors() and not copied.list_events() and not copied.list_assertions()
        )
        assert not copied.list_review_patch_decision_receipts()
    edit_receipt = cli_decision(edited_db, edit_decision, revised_path)
    assert execute(edited_db, edit_decision, revised) == edit_receipt
    with sqlite_ledger_transaction(edited_db, create=False) as copied:
        prior_by_id = {change.id: change for change in prior_proposals}
        for result in edit_receipt.results:
            changed = copied.get_proposed_change(result.proposal_id)
            assert changed is not None
            if result.disposition == "edited":
                assert changed.review_status is ReviewStatus.EDITED
                assert (
                    changed.original_proposed_json == prior_by_id[result.proposal_id].proposed_json
                )
                assert changed.proposed_json == prior_by_id[result.proposal_id].proposed_json
        (saved_event,) = copied.list_events()
        (saved_assertion,) = copied.list_assertions()
        assert saved_event.participant_actor_ids == (actor_op.record_id,)
        assert saved_assertion.predicate == "reported"
        assert saved_assertion.relation_label == "write"
        evidence_ids = revised.operations[-1].accepted_record["evidence_target_ids"]
        assert isinstance(evidence_ids, list)
        assert saved_assertion.evidence_target_ids == tuple(evidence_ids)
        assert len(copied.list_assertion_evidence_links()) - len(prior_links) == 2
        assert copied.list_review_patch_decision_receipts() == (edit_receipt,)
    with pytest.raises(ValueError, match="conflict"):
        execute(copy_db, decision.model_copy(update={"reason": "different reason"}))
    with pytest.raises(ValueError, match="conflict"):
        execute(
            copy_db,
            decision.model_copy(
                update={"expected_plan_revision_sha256": alternative_preview.revision_sha256}
            ),
            alternative_preview,
        )
    with sqlite_ledger_transaction(copy_db, create=False) as copied:
        assert (
            len(copied.list_actors())
            == len(copied.list_events())
            == len(copied.list_assertions())
            == 1
        )
        assert len(copied.list_assertion_evidence_links()) - len(prior_links) == 2
        (saved_assertion,) = copied.list_assertions()
        assert saved_assertion.relation_label == "write"
        assert saved_assertion.predicate is None
        assert saved_assertion.relation_text == "wrote"
        assert saved_assertion.qualified_event_id == event_op.record_id
        from kotekomi_application.knowledge_graph_retrieval import (
            build_knowledge_graph_retrieval_state,
        )

        _, nodes, edges, _ = build_knowledge_graph_retrieval_state(copied)
        assert next(n for n in nodes if n.node_id == saved_assertion.id).label == "wrote"
        assert any(
            e.edge_type == "assertion_event"
            and e.source_node_id == saved_assertion.id
            and e.target_node_id == event_op.record_id
            for e in edges
        )
        assert copied.list_review_patch_decision_receipts() == (receipt,)
        accepted_base = copied.read_current_accepted_graph_base()
        corrupt_base = accepted_base.model_copy(
            update={
                "records": tuple(
                    row for row in accepted_base.records if row.id != event_op.record_id
                ),
            }
        )
        with pytest.raises(ValueError, match="dangling graph reference"):
            type(accepted_base).model_validate_json(corrupt_base.model_dump_json())
        assert saved_assertion.source_relation is not None
        wrong = saved_assertion.model_copy(
            update={
                "source_relation": saved_assertion.source_relation.model_copy(
                    update={"exact_text": "other"}
                ),
            }
        )
        wrong_base = accepted_base.model_copy(
            update={
                "records": tuple(
                    wrong if row.id == saved_assertion.id else row for row in accepted_base.records
                ),
            }
        )
        with pytest.raises(ValueError, match="source relation differs"):
            type(accepted_base).model_validate_json(wrong_base.model_dump_json())
    # Reject only the draft Event. The exact source claim is independently reviewable.
    with sqlite_ledger_transaction(event_rejected_db, create=False, immediate=True) as copied:
        reject_proposed_change(
            ReviewProposedChangeInput(
                event_op.proposal_id, "reviewer", NOW, reason="Event draft not needed"
            ),
            copied,
        )
        from kotekomi_application.graph_patch_review import build_review_patch_board

        detached_board = build_review_patch_board(request.ingestion_run_id, copied, archive)
        detached_patch = next(p for p in detached_board.patches if p.id == request.patch_id)
        detached_proof = detached_patch.proofs[0]
        assert (
            detached_patch.status == "ready" and detached_proof.event_attachment_proposal_id is None
        )
        detached_request = request.model_copy(
            update={"expected_revision_sha256": detached_board.revision_sha256}
        )
        detached = plan_review_patch(
            detached_request,
            copied,
            archive,
            validate_event_proposal_acceptance(
                event_rejected_db, tmp_path / "state/archive", copied
            ),
        )
        assert {op.record_type for op in detached.operations} == {"Actor", "Assertion"}
    detached_decision = decision.model_copy(
        update={
            "expected_board_revision_sha256": detached_request.expected_revision_sha256,
            "expected_plan_revision_sha256": detached.revision_sha256,
        }
    )
    detached_receipt = execute(event_rejected_db, detached_decision, detached)
    assert execute(event_rejected_db, detached_decision, detached) == detached_receipt
    with sqlite_ledger_transaction(event_rejected_db, create=False) as copied:
        (standalone,) = copied.list_assertions()
        assert standalone.relation_text == "wrote" and standalone.qualified_event_id is None
        assert not copied.list_events()
        rejected_event = copied.get_proposed_change(event_op.proposal_id)
        assert rejected_event is not None and rejected_event.review_status is ReviewStatus.REJECTED
        _, nodes, edges, _ = build_knowledge_graph_retrieval_state(copied)
        assert next(n for n in nodes if n.node_id == standalone.id).label == "wrote"
        assert not any(e.edge_type == "assertion_event" for e in edges)
    reject = decision.model_copy(update={"decision": "reject", "reason": "not accepted"})
    rejected = cli_decision(rejected_db, reject)
    assert execute(rejected_db, reject) == rejected
    with sqlite_ledger_transaction(rejected_db, create=False) as copied:
        assert (
            not copied.list_actors() and not copied.list_events() and not copied.list_assertions()
        )
        assert copied.list_assertion_evidence_links() == prior_links
        changed = [
            after.id
            for before, after in zip(prior_proposals, copied.list_proposed_changes(), strict=True)
            if after != before
        ]
        assert changed == [request.proof_proposal_id]
        assert copied.list_review_patch_decision_receipts() == (rejected,)


@dataclass
class AuthoredQuoteFixture:
    config: Path
    paragraphs: tuple[str, str, str]
    positive: bool
    support_expected: bool
    inputs: list[ModelTaskRequest]
    quote_support_calls: list[ModelTaskRequest]
    legacy_inner_probe: bool = False


def seed_authored_quote_fixture(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, case: str = "native"
) -> AuthoredQuoteFixture:
    """Run the original ordinary authored-quote fixture up to pending review."""
    from kotekomi_domain import DocumentRepresentationBundle
    from kotekomi_domain.models import (
        canonical_representation_digest,
        pdf_tagged_blockquote_edge,
    )
    from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

    from packages.pipelines.tests.support.operator_journey_fixtures import (
        write_fixture_ingestion_config,
    )

    preceding = {
        "competing": "Mira and Leo wrote:",
        "held": "Mira wrote the note:",
        "negative": "Mira did not write:",
        "nested": "Mira considered writing:",
        "unrelated": "Mira finished:",
    }.get(case, "Mira wrote:")
    quote_text = {
        "nested_quote": "Leo announced a plan.",
        "inner_standing": "Leo is a doctor.",
    }.get(case, "The permit remains open.")
    paragraphs = (preceding, quote_text, "The library closes today.")
    positive = case in {"native", "nested_quote", "inner_standing"}
    support_expected = positive or case in {"unsupported", "neutral"}
    text = "\n\n".join(paragraphs)

    class AuthoredQuoteParser(QuotationPdfParser):
        def parse(self, parse_input: PdfParseInput) -> PdfParseResult:
            result = super().parse(parse_input)
            bundle = result.representation_bundle
            assert bundle is not None
            quote = bundle.nodes[2]
            edge = pdf_tagged_blockquote_edge(
                quote, object_id="7 0", mcids=(1, 2), visible_sha256="a" * 64
            )
            edges = (*bundle.edges, edge)
            digest = canonical_representation_digest(
                bundle.representation,
                text_views=bundle.text_views,
                nodes=bundle.nodes,
                edges=edges,
                source_regions=bundle.source_regions,
                quality_report=bundle.quality_report,
            )
            updated = DocumentRepresentationBundle.model_validate(
                bundle.model_copy(
                    update={
                        "edges": edges,
                        "representation": bundle.representation.model_copy(
                            update={"canonical_output_digest": digest}
                        ),
                    }
                ).model_dump()
            )
            return replace(result, representation_bundle=updated)

    def parser(_: DoclingPdfParserConfig) -> AuthoredQuoteParser:
        return AuthoredQuoteParser(text, paragraphs)

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    config = write_fixture_ingestion_config(tmp_path)
    if case != "held":
        from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval

        from packages.pipelines.tests.support.operator_journey_fixtures import (
            dependency_analysis,
            install_ingestion_analysis_fixtures,
            install_predicate_argument_fixture,
        )

        rows = (
            [
                ("Mira", "PROPN", "nsubj", 4),
                ("and", "CCONJ", "cc", 3),
                ("Leo", "PROPN", "conj", 1),
                ("wrote", "VERB", "root", 0),
                (":", "PUNCT", "punct", 4),
            ]
            if case == "competing"
            else [
                ("Mira", "PROPN", "nsubj", 2),
                ("wrote", "VERB", "root", 0),
                (":", "PUNCT", "punct", 2),
            ]
        )
        names = ("Mira", "Leo") if case == "competing" else ("Mira",)
        predicate = "wrote"
        lemma = "write"
        if case == "negative":
            predicate = "write"
            rows = [
                ("Mira", "PROPN", "nsubj", 4),
                ("did", "AUX", "aux", 4),
                ("not", "PART", "advmod", 4),
                ("write", "VERB", "root", 0),
                (":", "PUNCT", "punct", 4),
            ]
        elif case == "nested":
            predicate = "writing"
            rows = [
                ("Mira", "PROPN", "nsubj", 2),
                ("considered", "VERB", "root", 0),
                ("writing", "VERB", "xcomp", 2),
                (":", "PUNCT", "punct", 2),
            ]
        elif case == "unrelated":
            predicate, lemma = "finished", "finish"
            rows = [
                ("Mira", "PROPN", "nsubj", 2),
                ("finished", "VERB", "root", 0),
                (":", "PUNCT", "punct", 2),
            ]

        class ReportingAnalyzer(ChosenAnalyzer):
            def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis:
                if request.source_text == preceding:
                    analysis = dependency_analysis(request.source_text, rows, lemma)
                    if case == "nested":
                        return replace(
                            analysis,
                            tokens=tuple(
                                replace(token, lemma="consider")
                                if token.text == "considered"
                                else token
                                for token in analysis.tokens
                            ),
                        )
                    return analysis
                if request.source_text == paragraphs[1]:
                    if case == "inner_standing":
                        return dependency_analysis(
                            request.source_text,
                            [
                                ("Leo", "PROPN", "nsubj", 4),
                                ("is", "AUX", "cop", 4),
                                ("a", "DET", "det", 4),
                                ("doctor", "NOUN", "root", 0),
                                (".", "PUNCT", "punct", 4),
                            ],
                            "be",
                        )
                    if case == "nested_quote":
                        return dependency_analysis(
                            request.source_text,
                            [
                                ("Leo", "PROPN", "nsubj", 2),
                                ("announced", "VERB", "root", 0),
                                ("a", "DET", "det", 4),
                                ("plan", "NOUN", "obj", 2),
                                (".", "PUNCT", "punct", 2),
                            ],
                            "announce",
                        )
                    return dependency_analysis(
                        request.source_text,
                        [
                            ("The", "DET", "det", 2),
                            ("permit", "NOUN", "nsubj", 3),
                            ("remains", "VERB", "root", 0),
                            ("open", "ADJ", "xcomp", 3),
                            (".", "PUNCT", "punct", 3),
                        ],
                        "remain",
                    )
                if request.source_text == paragraphs[2]:
                    return dependency_analysis(
                        request.source_text,
                        [
                            ("The", "DET", "det", 2),
                            ("library", "NOUN", "nsubj", 3),
                            ("closes", "VERB", "root", 0),
                            ("today", "ADV", "advmod", 3),
                            (".", "PUNCT", "punct", 3),
                        ],
                        "close",
                    )
                return super().analyze(request)

        install_ingestion_analysis_fixtures(
            monkeypatch,
            analyzer=ReportingAnalyzer(),
            event_verb=(predicate, "considered", "announced"),
        )
        empty_proposer = _FixtureMentionProposer.propose

        def propose(
            runtime: _FixtureMentionProposer, req: MentionProposalInput
        ) -> MentionProposalBatch:
            pinned = empty_proposer(runtime, req)
            if req.source_segments and req.source_segments[0].exact_text == preceding:
                return replace(pinned, proposals=named_mentions(names, req).proposals)
            if (
                case in {"nested_quote", "inner_standing"}
                and req.source_segments
                and req.source_segments[0].exact_text == quote_text
            ):
                return replace(
                    pinned,
                    proposals=tuple(
                        replace(proposal, type_hints=("person",))
                        for proposal in named_mentions(("Leo",), req).proposals
                    ),
                )
            return pinned

        monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)

        def frames(window: tuple[str, ...]) -> tuple[tuple[PredicateRoleInterval, ...], ...]:
            if case == "nested_quote" and "announced" in window:
                return (
                    (
                        PredicateRoleInterval(label="ARG0", start=0, end=1),
                        PredicateRoleInterval(label="PRED", start=1, end=2),
                        PredicateRoleInterval(label="ARG1", start=2, end=len(window) - 1),
                    ),
                )
            if predicate not in window:
                return ()
            index = window.index(predicate)
            return (
                (
                    *(
                        PredicateRoleInterval(
                            label="ARG0", start=window.index(name), end=window.index(name) + 1
                        )
                        for name in names
                    ),
                    PredicateRoleInterval(label="PRED", start=index, end=index + 1),
                ),
            )

        config = install_predicate_argument_fixture(monkeypatch, tmp_path, frames).config_on()

    if case == "neutral":
        from kotekomi_application.semantic_proposition import (
            NaturalLanguageInferenceExecution,
            NaturalLanguageInferenceInput,
        )
        from kotekomi_pipelines.hybrid_document_ingestion import _FixtureNli

        original_nli = _FixtureNli.classify

        def neutral_nli(
            runtime: _FixtureNli, request: NaturalLanguageInferenceInput
        ) -> NaturalLanguageInferenceExecution:
            result = original_nli(runtime, request)
            if request.hypothesis == f"Mira wrote: {quote_text}":
                return replace(result, entailment_score=0.01, neutral_score=0.98)
            return result

        monkeypatch.setattr(_FixtureNli, "classify", neutral_nli)

    original = FixtureModelTaskRuntime.run_model_task
    inputs: list[ModelTaskRequest] = []
    quote_support_calls: list[ModelTaskRequest] = []
    fixture = AuthoredQuoteFixture(
        config, paragraphs, positive, support_expected, inputs, quote_support_calls
    )

    def observe(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        if task.execution_spec.schema_id == "hybrid_mention_occurrence_selection_text_v1":
            if b"[authored_quote_preceding_source_context]" in task.rendered_input:
                # The exact earlier paragraph is durable before the later HP1 call.
                path = tmp_path / "state/kotekomi.db"
                with sqlite3.connect(f"file:{path}?mode=ro", uri=True) as connection:
                    assert connection.execute(
                        "select ordinal from ingestion_paragraph_checkpoints order by ordinal"
                    ).fetchall() == [(0,)]
            inputs.append(task)
        response = original(runtime, task)
        if fixture.legacy_inner_probe and task.task_type == "hybrid_event_presentation":
            return replace(
                response,
                raw_output=(
                    b"polarity: affirmed\nmodality: actual\nattribution: source_narrator\n"
                    b"reason: Legacy positive source fixture."
                ),
            )
        if fixture.legacy_inner_probe and task.task_type == "hybrid_semantic_source_support":
            return replace(
                response,
                raw_output=b"outcome: directly_supported\nreason: Legacy exact inner source.",
            )
        if (
            case in {"inner_standing", "nested_quote"}
            and task.task_type == "hybrid_standing_fact_proposal"
            and quote_text.encode() in task.rendered_input
        ):
            return replace(response, raw_output=b"fact: c1 | o2 | literal | o3-o4")
        if (
            case in {"inner_standing", "nested_quote"}
            and task.task_type == "hybrid_standing_fact_qualification"
            and quote_text.encode() in task.rendered_input
        ):
            pytest.fail("Quoted inner standing fact must not be qualified as narrator truth.")
        if task.task_type == "hybrid_semantic_source_support":
            packet_input = json.loads(task.rendered_input.partition(b"\n\n[task]\n")[2])
            if "authored_quote" in packet_input.get("evidence_target", {}):
                assert support_expected
                quote_support_calls.append(task)
                assert packet_input["evidence_target"] == {
                    "reporting_carrier": paragraphs[0],
                    "authored_quote": paragraphs[1],
                }
                assert packet_input["semantic_statement"] == f"Mira wrote: {quote_text}"
                return replace(
                    response,
                    raw_output=(
                        b"outcome: ambiguous\nreason: The exact quote attribution is unclear."
                        if case == "unsupported"
                        else b"outcome: directly_supported\n"
                        b"reason: The source explicitly attributes the authored quote to Mira."
                    ),
                )
        if (
            case != "held"
            and task.execution_spec.schema_id == "hybrid_mention_interpretation_text_v3"
            and any(
                name in task.rendered_input
                for name in (b"candidate_text: Mira", b"candidate_text: Leo")
            )
        ):
            support = next(
                line.removeprefix("candidate_source: ")
                for line in task.rendered_input.decode().splitlines()
                if line.startswith("candidate_source: ")
            )
            return replace(
                response,
                raw_output=(
                    "referentiality: specific_entity\ncontextual_kind: person\n"
                    f"discourse_role: participant\nsupport: {support}\n"
                ).encode(),
            )
        return response

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", observe)
    err = StringIO()
    result = run_ingestion_workflow(
        config_path=config,
        source_file_path=PDF_FIXTURE,
        source_url="https://example.test/authored-quote-context",
        stdout=StringIO(),
        stderr=err,
    )
    assert result.ingestion_code == 0, err.getvalue()
    assert len(inputs) == 3
    assert len(quote_support_calls) == int(support_expected)
    return fixture


@pytest.mark.parametrize(
    "case",
    (
        "held",
        "native",
        "competing",
        "negative",
        "nested",
        "unrelated",
        "unsupported",
        "neutral",
        "nested_quote",
        "inner_standing",
    ),
)
def test_ordinary_hp1_reads_preceding_authored_quote_context_without_borrowing_evidence(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    case: str,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from kotekomi_application.context_planning import (
        ContextCandidateRole,
        ContextManifestInput,
        ContextManifestStatus,
        ContextModelProfile,
        ContextPlanningOutcome,
        _analysis_unit,
        _evidence_candidates_for_context,
        _manifest,
        _persist_analysis_unit,
        _persist_outcome,
        _quote_only_predecessors,
        _render_context,
        authored_quote_predecessor,
        build_context_manifest,
        load_analysis_unit,
        load_context_manifest,
        verify_context_manifest,
    )
    from kotekomi_domain.models import (
        PDF_TAGGED_BLOCKQUOTE_EDGE,
        DocumentEdgeProvenanceKind,
    )
    from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

    from packages.application.tests.test_context_planning import ExactWhitespaceTokenizer

    fixture = seed_authored_quote_fixture(tmp_path, monkeypatch, case)
    config, paragraphs = fixture.config, fixture.paragraphs
    preceding, quote_text, _ = paragraphs
    positive, support_expected = fixture.positive, fixture.support_expected
    inputs, quote_support_calls = fixture.inputs, fixture.quote_support_calls
    rejected_quote: ProposedChange | None = None
    with sqlite_ledger_transaction(tmp_path / "state/kotekomi.db", create=False) as ledger:
        (representation,) = ledger.list_document_representations()
        bundle = ledger.get_document_representation_bundle(representation.id)
        assert bundle is not None
        prior, quote, future = tuple(n for n in bundle.nodes if n.node_type == "paragraph")
        manifests = {
            manifest.evidence_candidates[0].node_id: manifest
            for task in inputs
            if (manifest := load_context_manifest(task.context_manifest_id, ledger))
        }
        manifest = manifests[quote.id]
        (candidate,) = [c for c in manifest.selected_candidates if c.node_id == prior.id]
        assert candidate.reason_code == "authored_quote_predecessor_v1"
        assert not candidate.required
        assert tuple(c.node_id for c in manifest.evidence_candidates) == (quote.id,)
        actual = next(
            task.rendered_input for task in inputs if task.context_manifest_id == manifest.id
        )
        context, _, local = actual.partition(b"\n\n[task]\n")
        assert b"[authored_quote_preceding_source_context]" in context
        assert paragraphs[0].encode() in context and paragraphs[2].encode() not in context
        assert paragraphs[0].encode() not in local
        assert paragraphs[1].encode() in context
        assert (
            b"o1 | Leo\no2 | announced\no3 | a\no4 | plan"
            if case == "nested_quote"
            else b"o1 | Leo\no2 | is\no3 | a\no4 | doctor"
            if case == "inner_standing"
            else b"o1 | The\no2 | permit\no3 | remains\no4 | open"
        ) in local
        assert b"Mira" not in local
        assert all(
            c.reason_code != "authored_quote_predecessor_v1"
            for node in (prior, future)
            for c in manifests[node.id].selected_candidates
        )
        # A current authored quote carries the exact committed predecessor
        # receipt and independent quote evidence, even when no native carrier
        # or speaker was admitted by the empty fixture.
        from kotekomi_application.hybrid_document_orchestration import (
            HybridDocumentPlan,
            HybridStageId,
            bind_paragraph_context,
            build_hybrid_paragraph_receipt,
            canonical_hybrid_paragraph_receipt_bytes,
            load_hybrid_pipeline_policy_manifest,
            validate_hybrid_paragraph_receipt,
        )
        from kotekomi_application.ingestion_inspection_reader import (
            load_committed_paragraph_receipts,
        )

        (run,) = ledger.list_ingestion_runs()
        archive = LocalArchiveStore(tmp_path / "state/archive")
        receipt_reads: list[str] = []
        original_read = LocalArchiveStore.read_hybrid_paragraph_receipt

        def count_receipt_read(store: LocalArchiveStore, receipt_id: str) -> bytes:
            receipt_reads.append(receipt_id)
            return original_read(store, receipt_id)

        with monkeypatch.context() as spy:
            spy.setattr(LocalArchiveStore, "read_hybrid_paragraph_receipt", count_receipt_read)
            first, second, third = load_committed_paragraph_receipts(run.id, ledger, archive)
        assert receipt_reads == [first.receipt.id, second.receipt.id, third.receipt.id]
        hp6 = second.stage_outputs[HybridStageId.HP6_EVENT_SEMANTICS]
        from kotekomi_application.hybrid_event_semantics import HybridEventSemanticsPreview

        assert isinstance(hp6, HybridEventSemanticsPreview)
        packet = hp6.authored_quote_context
        assert packet is not None
        assert packet.prior_receipt_id == first.receipt.id
        assert packet.quote_node_id == quote.id
        if support_expected or case == "negative":
            carrier = packet.candidate
            assert carrier is not None, hp6.model_dump_json()
            assert packet.hold_reason is None
            assert (carrier.subject.text, carrier.predicate.text) == (
                "Mira",
                "write" if case == "negative" else "wrote",
            )
            assert carrier.predicate_lemma == "write"
            support_target = ledger.get_evidence_target(carrier.carrier_evidence_target_id)
            assert support_target is not None
            assert (support_target.node_ids, support_target.exact_text) == ((prior.id,), preceding)
            assert support_target.id != packet.quote_evidence_target_id
            assert carrier.subject_proposal_id in first.receipt.proposed_change_ids
            assert carrier.event_proposal_id in first.receipt.proposed_change_ids
        else:
            assert (
                packet.candidate is None
                and packet.hold_reason == "no_unique_admitted_reporting_carrier"
            )
        assert third.receipt.context_packet is None
        target = ledger.get_evidence_target(packet.quote_evidence_target_id)
        assert target is not None
        assert (target.node_ids, target.exact_text) == ((quote.id,), paragraphs[1])
        from kotekomi_application.committed_graph_delta import (
            CommittedGraphDelta,
            open_committed_graph_fold,
            read_committed_graph_prefix,
        )

        prefix = read_committed_graph_prefix(run.id, ledger, archive)
        quote_neighborhoods = prefix.qualified_authored_quote_neighborhoods
        assert len(quote_neighborhoods) == int(positive)
        from kotekomi_application.graph_patch_review import build_review_patch_board

        board = build_review_patch_board(run.id, ledger, archive)
        report_patches = [patch for patch in board.patches if patch.source_kind == "authored_quote"]
        assert len(report_patches) == int(positive)
        assert run.ingestion_change_set_id is not None
        change_set = ledger.get_ingestion_change_set(run.ingestion_change_set_id)
        assert change_set is not None
        assert {member.proposal_id for member in board.members} == set(
            change_set.proposed_change_ids
        )
        assert not ledger.list_assertions()
        if positive:
            (report_patch,) = report_patches
            assert len(report_patch.root_proposal_ids) == 1
            assert len(report_patch.dependency_proposal_ids) >= 2
            if case == "native":
                _assert_atomic_quote_patch_review(
                    tmp_path, config, archive, board, report_patch, monkeypatch, capsys
                )
            from kotekomi_application.graph_patch_review import (
                _project_board,  # pyright: ignore[reportPrivateUsage]
            )
            from kotekomi_application.hybrid_proposed_changes import PlannedProposedChange

            current = {
                member.proposal_id: ledger.get_proposed_change(member.proposal_id)
                for member in board.members
            }
            actual = {key: value for key, value in current.items() if value is not None}
            planned = tuple(
                PlannedProposedChange(
                    id=value.id,
                    proposed_json=value.proposed_json,
                    source_id=str(value.source_id),
                    document_id=str(value.document_id),
                    provenance_activity_id=str(value.provenance_activity_id),
                )
                for value in actual.values()
            )
            event_member = next(
                m
                for m in board.members
                if m.proposal_id in report_patch.dependency_proposal_ids
                and m.record_type == "Event"
            )
            event_change = actual[event_member.proposal_id]
            body = json.loads(json.dumps(event_change.proposed_json))
            body["record"]["participant_actor_ids"] = [
                m.record_id
                for m in board.members
                if m.proposal_id in report_patch.dependency_proposal_ids
                and m.record_type == "Actor"
            ]
            updated = event_change.model_copy(
                update={
                    "original_proposed_json": event_change.proposed_json,
                    "proposed_json": body,
                }
            )
            _, changed = _project_board(
                planned, {**actual, event_member.proposal_id: updated}, prefix
            )
            held = next(p for p in changed if p.id == report_patch.id)
            assert held.status == "ready"
            assert not held.blocked_reasons
            assert held.proofs[0].event_attachment_omission == "event_proposal_changed"
            assert event_member.proposal_id not in held.proofs[0].dependency_proposal_ids
            assert held.proofs[0].neighborhood == report_patch.proofs[0].neighborhood
            root_id = report_patch.root_proposal_ids[0]
            root_change = actual[root_id]
            _, changed_root = _project_board(
                planned,
                {
                    **actual,
                    root_id: root_change.model_copy(
                        update={
                            "original_proposed_json": root_change.proposed_json,
                            "proposed_json": {
                                **root_change.proposed_json,
                                "stable_label": "changed",
                            },
                        }
                    ),
                },
                prefix,
            )
            held_root = next(p for p in changed_root if p.id == report_patch.id)
            assert held_root.status == "held"
            assert f"current_proposal_body_changed:{root_id}" in held_root.proofs[0].blocked_reasons
            # Synthetic projection-only alternate proof: the same exact root
            # retains independent prerequisites. This is not a new HP9 capture.
            if case == "native":
                from kotekomi_application.document_entity_reconciliation import (
                    document_proposed_change_id,
                )

                root_change = next(c for c in planned if c.id == report_patch.root_proposal_ids[0])
                event_plan = next(c for c in planned if c.id == event_member.proposal_id)
                alternate_root_parent = "pcg_" + "d" * 24
                alternate_event_parent = "pcg_" + "e" * 24
                alternate_event_id = "evt_" + "f" * 24

                def alternate(
                    change: PlannedProposedChange, parent: str, event: bool = False
                ) -> PlannedProposedChange:
                    body = json.loads(json.dumps(change.proposed_json))
                    body["identity_reconciliation"]["parent_proposed_change_id"] = parent
                    if event:
                        body["record"]["id"] = alternate_event_id
                        body["stable_label"] = alternate_event_id
                    return change.model_copy(
                        update={
                            "id": document_proposed_change_id(change.provenance_activity_id, body),
                            "proposed_json": body,
                        }
                    )

                alt_root = alternate(root_change, alternate_root_parent)
                alt_event = alternate(event_plan, alternate_event_parent, event=True)
                origin = quote_neighborhoods[0]
                root_parent = origin.assertion_proposal_id
                event_parent = origin.event_proposal_id
                new_deltas: list[CommittedGraphDelta] = []
                for delta in prefix.deltas:
                    extras = [
                        ref.model_copy(update={"proposal_id": alternate_root_parent})
                        for ref in delta.planned_records
                        if ref.proposal_id == root_parent
                    ] + [
                        ref.model_copy(
                            update={
                                "proposal_id": alternate_event_parent,
                                "record_id": alternate_event_id,
                            }
                        )
                        for ref in delta.planned_records
                        if ref.proposal_id == event_parent
                    ]
                    new_deltas.append(
                        delta.model_copy(
                            update={"planned_records": (*delta.planned_records, *extras)}
                        )
                    )
                alternate_prefix = prefix.model_copy(
                    update={
                        "deltas": tuple(new_deltas),
                        "qualified_authored_quote_neighborhoods": (
                            origin,
                            origin.model_copy(
                                update={
                                    "assertion_proposal_id": alternate_root_parent,
                                    "event_proposal_id": alternate_event_parent,
                                    "event_id": alternate_event_id,
                                }
                            ),
                        ),
                    }
                )
                alternative_actual = {
                    **actual,
                    alt_root.id: actual[root_change.id].model_copy(
                        update={
                            "id": alt_root.id,
                            "proposed_json": alt_root.proposed_json,
                        }
                    ),
                    alt_event.id: event_change.model_copy(
                        update={
                            "id": alt_event.id,
                            "proposed_json": alt_event.proposed_json,
                            "review_status": ReviewStatus.REJECTED,
                        }
                    ),
                }
                _, alternatives = _project_board(
                    (*planned, alt_root, alt_event), alternative_actual, alternate_prefix
                )
                grouped = next(p for p in alternatives if p.id == report_patch.id)
                assert grouped.status == "ready" and not grouped.blocked_reasons
                by_id = {proof.proposal_id: proof for proof in grouped.proofs}
                assert by_id[root_change.id].status == "ready"
                assert (
                    by_id[root_change.id].dependency_proposal_ids
                    == report_patch.dependency_proposal_ids
                )
                assert by_id[alt_root.id].status == "ready"
                assert alt_event.id not in by_id[alt_root.id].dependency_proposal_ids
                assert (
                    by_id[alt_root.id].event_attachment_omission
                    == "event_unavailable_for_attachment"
                )
                assert not by_id[alt_root.id].blocked_reasons
                alternative_actual[alt_event.id] = alternative_actual[alt_event.id].model_copy(
                    update={
                        "review_status": ReviewStatus.PENDING,
                        "proposed_json": {
                            **alt_event.proposed_json,
                            "stable_label": "changed",
                        },
                    }
                )
                _, alternatives = _project_board(
                    (*planned, alt_root, alt_event), alternative_actual, alternate_prefix
                )
                grouped = next(p for p in alternatives if p.id == report_patch.id)
                assert grouped.status == "ready"
                changed_proof = next(p for p in grouped.proofs if p.proposal_id == alt_root.id)
                assert changed_proof.status == "ready"
                assert changed_proof.event_attachment_omission == "event_proposal_changed"
                alternative_actual[alt_root.id] = alternative_actual[alt_root.id].model_copy(
                    update={
                        "review_status": ReviewStatus.REJECTED,
                    }
                )
                _, alternatives = _project_board(
                    (*planned, alt_root, alt_event), alternative_actual, alternate_prefix
                )
                grouped = next(p for p in alternatives if p.id == report_patch.id)
                assert grouped.status == "ready"
                assert (
                    next(p for p in grouped.proofs if p.proposal_id == alt_root.id).status
                    == "history"
                )
            assert {context.exact_text for context in report_patch.source_contexts} == {
                preceding,
                quote_text,
            }
            assert (
                report_patch.proofs[0].parent_proposal_id
                == quote_neighborhoods[0].assertion_proposal_id
            )
            (neighborhood,) = quote_neighborhoods
            assert packet.candidate is not None and hp6.authored_quote_attribution is not None
            carrier = packet.candidate
            assert neighborhood.event_mention_id == carrier.event_mention_id
            assert neighborhood.event_proposal_id == carrier.event_proposal_id
            assert neighborhood.subject_mention_id == carrier.subject_candidate_id
            assert neighborhood.subject_proposal_id == carrier.subject_proposal_id
            assert (
                neighborhood.complete_proposition_id
                == hp6.authored_quote_attribution.proposition.id
            )
            assert neighborhood.carrier.evidence_target_id == carrier.carrier_evidence_target_id
            assert neighborhood.quote.evidence_target_id == packet.quote_evidence_target_id
            assert neighborhood.carrier.source_context.exact_text == preceding
            assert neighborhood.quote.source_context.exact_text == quote_text
            assert neighborhood.carrier.source_context.location.node_ids == (prior.id,)
            assert neighborhood.quote.source_context.location.node_ids == (quote.id,)
            assert neighborhood.subject_expression.text == "Mira"
            assert neighborhood.predicate_expression.text == "wrote"
            assert neighborhood.literal_object.text == quote_text
            literal = report_patch.proofs[0].literal_object_source
            relation = report_patch.proofs[0].source_relation
            assert literal is not None and relation is not None
            assert literal.exact_text == quote_text
            assert literal.evidence_target_id == neighborhood.quote.evidence_target_id
            assert relation.evidence_target_id == neighborhood.carrier.evidence_target_id
            assert literal.evidence_target_id != relation.evidence_target_id
            assert neighborhood.status == "qualified_pending"
            assert neighborhood.epistemic_scope.value == "source_report"
            assert neighborhood.attribution_basis is AttributionBasis.REPORTED_BY_SOURCE
            assert not any(
                edge.id == neighborhood.subject_edge_id
                for delta in prefix.deltas
                for edge in delta.qualified_subject_edges
            )
        if case == "native":
            # Prepare uses the same earlier committed delta, not a future
            # mention or second HP-9 reconciliation. Read appears after apply.
            from kotekomi_application.hybrid_standing_facts import StandingFactPlan

            checkpoints = ledger.list_ingestion_paragraph_checkpoints(run.id)
            assert run.source_id is not None
            source_id = run.source_id
            assert packet.candidate is not None
            carrier = packet.candidate
            fold = open_committed_graph_fold(run.id, ledger, archive)
            first_delta = fold.prepare(checkpoints[0], first, source_id=source_id, ledger=ledger)
            assert checkpoints[0].graph_delta_sha256 is not None
            fold.apply(first_delta, checkpoints[0].graph_delta_sha256)
            assert not fold.snapshot().qualified_authored_quote_neighborhoods
            quote_plan = second.stage_outputs[HybridStageId.HP10_STANDING_FACTS]
            assert isinstance(quote_plan, StandingFactPlan)
            (quote_change,) = [
                change
                for change in quote_plan.proposed_changes
                if isinstance(hybrid := change.proposed_json.get("hybrid_lineage"), dict)
                and "authored_quote_complete_proposition_id" in hybrid
            ]
            for wrong_targets in (
                [packet.quote_evidence_target_id],
                [packet.quote_evidence_target_id, carrier.carrier_evidence_target_id],
                [carrier.carrier_evidence_target_id, "etg_" + "f" * 24],
            ):
                body = json.loads(json.dumps(quote_change.proposed_json))
                body["record"]["evidence_target_ids"] = wrong_targets
                altered = quote_change.model_copy(update={"proposed_json": body})
                bad_plan = quote_plan.model_copy(
                    update={
                        "proposed_changes": tuple(
                            altered if change.id == quote_change.id else change
                            for change in quote_plan.proposed_changes
                        )
                    }
                )
                forged = replace(
                    second,
                    stage_outputs={
                        **second.stage_outputs,
                        HybridStageId.HP10_STANDING_FACTS: bad_plan,
                    },
                )
                with pytest.raises(ValueError, match="Authored quote"):
                    fold.prepare(checkpoints[1], forged, source_id=source_id, ledger=ledger)
            second_delta = fold.prepare(checkpoints[1], second, source_id=source_id, ledger=ledger)
            assert not fold.snapshot().qualified_authored_quote_neighborhoods
            assert checkpoints[1].graph_delta_sha256 is not None
            fold.apply(second_delta, checkpoints[1].graph_delta_sha256)
            assert fold.snapshot().qualified_authored_quote_neighborhoods == quote_neighborhoods
            assert fold.snapshot().deltas == prefix.deltas[:2]
        assert second.receipt.context_packet is not None
        assert second.receipt.context_packet.authored_quote == packet
        both_contexts = bind_paragraph_context(second.receipt.input_fingerprint, "b" * 64, packet)
        assert both_contexts is not None and both_contexts.authored_quote == packet
        assert both_contexts.named_source_semantic_sha256 == "b" * 64
        assert (
            both_contexts.semantic_packet_sha256
            != second.receipt.context_packet.semantic_packet_sha256
        )
        assert (
            packet.prior_receipt_sha256
            == hashlib.sha256(canonical_hybrid_paragraph_receipt_bytes(first.receipt)).hexdigest()
        )
        manifest_policy = load_hybrid_pipeline_policy_manifest(
            second.receipt.policy_manifest_id, archive
        )
        work = manifest_policy.work_items[1]
        plan = HybridDocumentPlan(manifest_policy, second.receipt.policy_manifest_sha256, "")
        future_digest = hashlib.sha256(
            canonical_hybrid_paragraph_receipt_bytes(third.receipt)
        ).hexdigest()
        tampered_packets = [
            None,
            packet.model_copy(
                update={
                    "prior_receipt_id": third.receipt.id,
                    "prior_receipt_sha256": future_digest,
                    "prior_node_id": future.id,
                }
            ),
            packet.model_copy(update={"quote_evidence_sha256": "f" * 64}),
            packet.model_copy(update={"prior_receipt_sha256": "f" * 64}),
        ]
        if packet.candidate is not None:
            tampered_packets.append(
                packet.model_copy(
                    update={
                        "candidate": packet.candidate.model_copy(
                            update={"subject_record_id": "act_" + "a" * 24}
                        )
                    }
                )
            )
        for forged_packet in tampered_packets:
            forged = build_hybrid_paragraph_receipt(
                plan=plan,
                work=work,
                context_manifest_id=second.receipt.context_manifest_id,
                stages=second.receipt.stages,
                proposed_change_ids=second.receipt.proposed_change_ids,
                context_packet=bind_paragraph_context(work.input_fingerprint, None, forged_packet),
            )
            with pytest.raises(
                ValueError,
                match="Authored quote|Paragraph Receipt does not match|Stored Hybrid coverage",
            ):
                validate_hybrid_paragraph_receipt(forged, manifest_policy, work, ledger, archive)
        from kotekomi_domain import ProposedAssertion
        from kotekomi_pipelines.event_review_workflow import validate_event_proposal_acceptance

        pending_outer = [
            row
            for row in ledger.list_proposed_changes()
            if row.review_status is ReviewStatus.PENDING
            and row.proposed_json.get("record_type") == "Assertion"
            and isinstance(lineage := row.proposed_json.get("hybrid_lineage"), dict)
            and "authored_quote_complete_proposition_id" in lineage
        ]
        if positive:
            (assertion_row,) = pending_outer
            claim = ProposedAssertion.model_validate_json(
                json.dumps(assertion_row.proposed_json["record"])
            )
            assert claim.relation_label == "write" and claim.object_value == paragraphs[1]
            assert claim.subject_entity_id is not None
            assert packet.candidate is not None
            assert claim.evidence_target_ids == (
                packet.candidate.carrier_evidence_target_id,
                packet.quote_evidence_target_id,
            )
            assert claim.epistemic_scope.value == "source_report"
            assert claim.attribution_basis is AttributionBasis.REPORTED_BY_SOURCE
            assert claim.qualifiers["predicate_expression"] == "wrote"
            assert (
                claim.qualifiers["polarity"] == "affirmed"
                and claim.qualifiers["modality"] == "actual"
            )
            identity = assertion_row.proposed_json["identity_reconciliation"]
            assert isinstance(identity, dict)
            rewrites = identity["rewritten_record_ids"]
            assert isinstance(rewrites, dict)
            assert claim.subject_entity_id == rewrites.get(
                packet.candidate.subject_record_id, packet.candidate.subject_record_id
            )
            links = assertion_row.proposed_json["evidence_links"]
            assert isinstance(links, list)
            assert all(isinstance(link, dict) for link in links)
            assert [link["evidence_target_id"] for link in links if isinstance(link, dict)] == list(
                claim.evidence_target_ids
            )
            from kotekomi_application.hybrid_proposed_changes import (
                HybridProposalPlan,
                submit_hybrid_proposal_plan,
            )

            quote_plan = second.stage_outputs[HybridStageId.HP7_PROPOSAL_PLAN]
            assert isinstance(quote_plan, HybridProposalPlan)
            with pytest.raises(ValueError, match="requires ordinary HP9 reconciliation"):
                submit_hybrid_proposal_plan(
                    quote_plan, submitted_at=datetime.now(UTC), ledger=ledger
                )
            validator = validate_event_proposal_acceptance(
                tmp_path / "state/kotekomi.db", tmp_path / "state/archive", ledger
            )
            validator(assertion_row)
            for modified in (
                claim.model_copy(update={"object_value": "A different quote."}),
                claim.model_copy(
                    update={"evidence_target_ids": tuple(reversed(claim.evidence_target_ids))}
                ),
            ):
                forged_row = assertion_row.model_copy(
                    update={
                        "proposed_json": {
                            **assertion_row.proposed_json,
                            "record": modified.model_dump(mode="json", exclude_none=True),
                        }
                    }
                )
                with pytest.raises(ValueError, match="exact published source proposition"):
                    validator(forged_row)
            # Remove only the positive assessment and associated execution
            # coverage from an otherwise canonical rehashed HP6. It cannot
            # masquerade as an ordinary hold with ready exact context.
            from kotekomi_application.hybrid_event_semantics import (
                _preview_id,
                canonical_hybrid_event_semantics_preview_bytes,
            )
            from kotekomi_application.hybrid_event_semantics_preview import (
                load_hybrid_event_semantics_preview,
            )

            attribution = hp6.authored_quote_attribution
            assert attribution is not None
            payload = hp6.model_dump(mode="json", exclude={"id", "authored_quote_attribution"})
            payload["extraction_task_ids"] = [
                t for t in payload["extraction_task_ids"] if t != attribution.extraction_task_id
            ]
            payload["model_run_ids"] = [
                r for r in payload["model_run_ids"] if r != attribution.model_run_id
            ]
            payload["traces"] = [
                t
                for t in payload["traces"]
                if attribution.proposition.id not in t["input_record_ids"]
            ]
            forged_preview = HybridEventSemanticsPreview.model_validate_json(
                json.dumps({"id": _preview_id(payload), **payload})
            )

            class ForgedQuoteArchive(LocalArchiveStore):
                def read_hybrid_event_semantics_preview(
                    self, preview_id: str
                ) -> tuple[bytes, HybridEventSemanticsPreview]:
                    if preview_id == forged_preview.id:
                        return canonical_hybrid_event_semantics_preview_bytes(
                            forged_preview
                        ), forged_preview
                    return super().read_hybrid_event_semantics_preview(preview_id)

            with pytest.raises(ValueError, match="Authored quote attribution omits or changes"):
                load_hybrid_event_semantics_preview(
                    forged_preview.id, ledger, ForgedQuoteArchive(tmp_path / "state/archive")
                )
        else:
            assert not pending_outer
        pending_assertions = [
            item
            for item in ledger.list_proposed_changes()
            if item.review_status is ReviewStatus.PENDING
            and item.proposed_json.get("record_type") == "Assertion"
        ]
        assert pending_assertions == pending_outer
        if case in {"inner_standing", "nested_quote"}:
            from kotekomi_application.hybrid_standing_facts import (
                StandingFactHoldReason,
                StandingFactPlan,
            )

            inner_plan = second.stage_outputs[HybridStageId.HP10_STANDING_FACTS]
            assert isinstance(inner_plan, StandingFactPlan)
            assert inner_plan.drafts and not inner_plan.qualifications
            assert all(
                StandingFactHoldReason.AUTHORED_QUOTE_ATTRIBUTION_REQUIRED in decision.reason_codes
                for decision in inner_plan.decisions
            )
            event_holds = [
                decision for decision in inner_plan.decisions if decision.event_alternatives
            ]
            assert bool(event_holds) == (case == "nested_quote")
            assert all(
                StandingFactHoldReason.EVENT_ROUTE_REQUIRED in decision.reason_codes
                for decision in event_holds
            )
        if case == "held":
            from kotekomi_application.hybrid_event_semantics import _preview_id

            assert not hp6.source_grounded_events
            contradictory = hp6.model_dump(mode="json", exclude={"id"})
            contradictory["governed_enrichment_requested"] = True
            with pytest.raises(ValueError, match="unattributed inner semantic"):
                HybridEventSemanticsPreview.model_validate_json(
                    json.dumps({"id": _preview_id(contradictory), **contradictory})
                )
        if support_expected:
            assert hp6.authored_quote_attribution is not None
            assert hp6.authored_quote_attribution.decision.disposition.value == (
                "supported" if positive else "held"
            )
        else:
            assert hp6.authored_quote_attribution is None
            assert "authored_quote_carrier_scope_held" in hp6.diagnostics
        if case == "nested_quote":
            # Reuse the exact HP4 source-bound native output, not another PDF
            # or a fabricated DirectEventAssessment. The disposable legacy
            # HP6 lane can qualify an inner narrator event with actual fixture
            # task/run receipts. A rehashed current-policy preview may not.
            from kotekomi_application.hybrid_event_semantics import _preview_id
            from kotekomi_application.hybrid_event_semantics_preview import (
                HybridEventSemanticsCommand,
                load_hybrid_event_semantics_preview,
                publish_hybrid_event_semantics_preview,
                run_hybrid_event_semantics_preview,
            )
            from kotekomi_application.staged_model_extraction import Uuid4ModelRunIdFactory
            from kotekomi_pipelines.config import load_ingestion_config
            from kotekomi_pipelines.hybrid_document_ingestion import _FixtureNli, _prompt_bytes
            from kotekomi_pipelines.model_runtime import generation_parameters

            pipeline_config, _ = load_ingestion_config(
                config_path=config, inspection_ledger_path=None
            )
            runtime_config = pipeline_config.model_execution
            runtime = FixtureModelTaskRuntime(runtime_config)
            legacy_prompts = _prompt_bytes()
            profile = ContextModelProfile(
                runtime_config.profile_name or "lm-studio",
                runtime_config.context_tokens,
                runtime_config.max_output_tokens,
                256,
            )
            fixture.legacy_inner_probe = True
            try:
                legacy = run_hybrid_event_semantics_preview(
                    command=HybridEventSemanticsCommand(
                        hp6.parent_preview_id,
                        profile,
                        generation_parameters(runtime_config),
                        governed_enrichment_requested=False,
                        direct_source_assertions_requested=True,
                        authored_quote_context=packet,
                    ),
                    ledger=ledger,
                    archive=archive,
                    model_runtime=runtime,
                    model_run_id_factory=Uuid4ModelRunIdFactory(),
                    tokenizer=runtime,
                    frame_selection_prompt_bytes=legacy_prompts[
                        "hybrid_event_frame_selection_v1.md"
                    ],
                    frame_fit_prompt_bytes=legacy_prompts["hybrid_event_frame_fit_v1.md"],
                    role_selection_prompt_bytes=legacy_prompts["hybrid_event_role_selection_v1.md"],
                    presentation_prompt_bytes=legacy_prompts["hybrid_event_presentation_v1.md"],
                    support_prompt_bytes=legacy_prompts["hybrid_semantic_support_v1.md"],
                    nli_runtime=_FixtureNli(),
                )
            finally:
                fixture.legacy_inner_probe = False
            publish_hybrid_event_semantics_preview(legacy, archive)
            assert (
                load_hybrid_event_semantics_preview(legacy.preview.id, ledger, archive)
                == legacy.preview
            )
            (inner,) = legacy.preview.direct_assessments
            assert inner.decision.disposition.value == "supported", legacy.preview.model_dump_json()
            assert (
                inner.bound.subject_name is not None
                and inner.bound.subject_name.text == "Leo"
                and inner.bound.predicate_label == "announce"
            )
            assert legacy.preview.parent_preview_id == hp6.parent_preview_id
            payload = hp6.model_dump(mode="json", exclude={"id"})
            payload["direct_assessments"] = [inner.model_dump(mode="json")]
            for key in ("extraction_task_ids", "model_run_ids"):
                payload[key] = list(
                    dict.fromkeys(
                        (
                            *payload[key],
                            *legacy.preview.model_dump(mode="json")[key],
                        )
                    )
                )
            trace_by_id = {t.id: t for t in (*hp6.traces, *legacy.preview.traces)}
            payload["traces"] = [
                t.model_dump(mode="json") for t in sorted(trace_by_id.values(), key=lambda t: t.id)
            ]
            with pytest.raises(ValueError, match="unattributed inner semantic"):
                HybridEventSemanticsPreview.model_validate_json(
                    json.dumps({"id": _preview_id(payload), **payload})
                )

        assert not ledger.list_assertions()
        if case == "native":
            (original_quote,) = pending_outer
            reject_proposed_change(
                ReviewProposedChangeInput(original_quote.id, "fixture-review", datetime.now(UTC)),
                ledger,
            )
            rejected_quote = ledger.get_proposed_change(original_quote.id)
            assert (
                rejected_quote is not None and rejected_quote.review_status is ReviewStatus.REJECTED
            )
            # This is pinned commit history, not current accepted authority.
            assert (
                read_committed_graph_prefix(
                    run.id, ledger, archive
                ).qualified_authored_quote_neighborhoods
                == quote_neighborhoods
            )
            assert not ledger.list_assertions()

        # The structural/budget adverses are independent of semantic outcome.
        # Keep both the short unique carrier and longer competing carrier; all
        # ten cases above still verify their live context, receipt and meaning.
        if case in {"native", "competing"}:
            # Use the existing context budget and cold verifier: an exact tiny profile
            # must retain focus and explicitly exclude the full preceding source block.
            unit = load_analysis_unit(manifest.analysis_unit_id, ledger)
            segment = next(s for s in manifest.rendered_segments if s.node_id == prior.id)
            focused_bytes = (
                manifest.rendered_input[: segment.start_byte]
                + manifest.rendered_input[segment.end_byte :]
            )
            tokenizer = ExactWhitespaceTokenizer()
            focus_count = tokenizer.count_tokens(focused_bytes)
            request = ContextManifestInput(
                analysis_unit=unit,
                model_profile=ContextModelProfile("quote-control-tiny", focus_count + 18, 16, 2),
                prompt_id=manifest.prompt_id,
                prompt_bytes=manifest.prompt_bytes,
                schema_id=manifest.schema_id,
                schema_bytes=manifest.schema_bytes,
                renderer_version=manifest.renderer_version,
                evidence_selection_policy_id=manifest.evidence_selection_policy_id,
                source_segment_policy_id=manifest.source_segment_policy_id,
            )
            tiny = build_context_manifest(request, ledger, tokenizer).manifest
            assert tiny.status is ContextManifestStatus.READY
            assert tiny.input_token_count == focus_count
            assert paragraphs[0].encode() not in tiny.rendered_input
            assert paragraphs[1].encode() in tiny.rendered_input
            (held,) = [
                item for item in tiny.excluded_candidates if item.candidate.node_id == prior.id
            ]
            assert held.reason_code == "quote_predecessor_exceeds_budget"
            assert tuple(e.node_id for e in tiny.evidence_candidates) == (quote.id,)
            assert (
                verify_context_manifest(
                    tiny.id, ledger, tokenizer, tiny.prompt_bytes, tiny.schema_bytes
                ).manifest
                == tiny
            )

            # Rehash omission and false budget hold through the actual manifest owner.
            for omitted in (True, False):
                forged_request = (
                    request
                    if omitted
                    else replace(
                        request,
                        model_profile=ContextModelProfile("false-quote-budget", 4096, 16, 2),
                    )
                )
                forged = _manifest(
                    forged_request,
                    tokenizer,
                    selected=tiny.selected_candidates,
                    excluded=tuple(item for item in tiny.excluded_candidates if item != held)
                    if omitted
                    else tiny.excluded_candidates,
                    rendered_input=tiny.rendered_input,
                    input_token_count=tiny.input_token_count,
                    segments=tiny.rendered_segments,
                    status=ContextManifestStatus.READY,
                    evidence_candidates=tiny.evidence_candidates,
                )
                _persist_outcome(ContextPlanningOutcome(forged), ledger)
                with pytest.raises(
                    ValueError, match="authored quote predecessor (coverage|budget hold)"
                ):
                    verify_context_manifest(
                        forged.id, ledger, tokenizer, forged.prompt_bytes, forged.schema_bytes
                    )

            # Rehash a valid-looking unit without its source-derived predecessor.
            stripped = _analysis_unit(
                representation_id=representation.id,
                task_type=unit.task_type,
                focus_nodes=(quote,),
                dependency_nodes=(),
                policy_id=unit.planner_policy_id,
            )
            _persist_analysis_unit(stripped, ledger)
            full_request = replace(
                request, model_profile=ContextModelProfile("quote-rehash", 4096, 16, 2)
            )
            omitted_unit = build_context_manifest(
                replace(full_request, analysis_unit=stripped), ledger, tokenizer
            ).manifest
            with pytest.raises(ValueError, match="authored quote predecessor dependency"):
                verify_context_manifest(
                    omitted_unit.id,
                    ledger,
                    tokenizer,
                    omitted_unit.prompt_bytes,
                    omitted_unit.schema_bytes,
                )

            # Even with an otherwise valid predecessor record, it cannot be a
            # second source of focus evidence.
            fake_focus = replace(
                candidate,
                role=ContextCandidateRole.FOCUS,
                reason_code="focus_node",
                required=True,
                priority=1,
                dependency_path=(),
            )
            both = (*manifest.selected_candidates, fake_focus)
            # Remove the paragraph-segment policy too, so the generic one-evidence
            # check cannot be the reason for refusing this disguised predecessor.
            full_request = replace(full_request, source_segment_policy_id=None)
            evidence = _evidence_candidates_for_context(
                full_request.evidence_selection_policy_id, both, bundle
            )
            assert prior.id in {item.node_id for item in evidence}
            rendered, segments = _render_context(
                both,
                evidence,
                bundle,
                prompt_bytes=full_request.prompt_bytes,
                schema_bytes=full_request.schema_bytes,
                evidence_selection_policy_id=full_request.evidence_selection_policy_id,
                source_segment_policy_id=full_request.source_segment_policy_id,
                source_segment_label=None,
            )
            disguised = _manifest(
                full_request,
                tokenizer,
                selected=both,
                excluded=(),
                rendered_input=rendered,
                input_token_count=tokenizer.count_tokens(rendered),
                segments=segments,
                status=ContextManifestStatus.READY,
                evidence_candidates=evidence,
            )
            _persist_outcome(ContextPlanningOutcome(disguised), ledger)
            with pytest.raises(ValueError, match="authored quote predecessor source binding"):
                verify_context_manifest(
                    disguised.id, ledger, tokenizer, disguised.prompt_bytes, disguised.schema_bytes
                )

            # Source-ordered structural context is never confused with an unrelated
            # adjacent or future paragraph, competing reading order, or forged native edge.
            quote_edge = next(e for e in bundle.edges if e.edge_type == PDF_TAGGED_BLOCKQUOTE_EDGE)
            reading_edge = next(
                e
                for e in bundle.edges
                if e.edge_type == "reading_order" and e.to_node_id == quote.id
            )
            assert authored_quote_predecessor(prior, bundle) is None
            assert not _quote_only_predecessors(bundle, (prior.id, quote.id))
            from kotekomi_application.context_planning import (
                FOCUS_NODE_EVIDENCE_SELECTION_V1,
                RetrievalSelectionAnalysisUnitInput,
                create_analysis_unit_from_retrieval_selection,
            )

            grouped = create_analysis_unit_from_retrieval_selection(
                RetrievalSelectionAnalysisUnitInput(
                    representation.id, (prior.id, quote.id), "quote-group-control", "extract"
                ),
                ledger,
            )
            grouped_manifest = build_context_manifest(
                replace(
                    request,
                    analysis_unit=grouped,
                    model_profile=ContextModelProfile("quote-group-control", 4096, 16, 2),
                    evidence_selection_policy_id=FOCUS_NODE_EVIDENCE_SELECTION_V1,
                    source_segment_policy_id=None,
                ),
                ledger,
                tokenizer,
            ).manifest
            assert tuple(e.node_id for e in grouped_manifest.evidence_candidates) == (
                prior.id,
                quote.id,
            )
            assert all(
                c.reason_code != "authored_quote_predecessor_v1"
                for c in grouped_manifest.selected_candidates
            )
            assert (
                authored_quote_predecessor(
                    quote,
                    bundle.model_copy(
                        update={"edges": tuple(e for e in bundle.edges if e != quote_edge)}
                    ),
                )
                is None
            )
            future_edge = reading_edge.model_copy(update={"from_node_id": future.id})
            assert (
                authored_quote_predecessor(
                    quote,
                    bundle.model_copy(
                        update={
                            "edges": tuple(
                                future_edge if e == reading_edge else e for e in bundle.edges
                            )
                        }
                    ),
                )
                is None
            )
            assert (
                authored_quote_predecessor(
                    quote, bundle.model_copy(update={"edges": (*bundle.edges, future_edge)})
                )
                is None
            )
            malformed = quote_edge.model_copy(
                update={"provenance_kind": DocumentEdgeProvenanceKind.PROPOSED}
            )
            with pytest.raises(ValueError, match="authored BlockQuote"):
                authored_quote_predecessor(
                    quote,
                    bundle.model_copy(
                        update={
                            "edges": tuple(
                                malformed if e == quote_edge else e for e in bundle.edges
                            )
                        }
                    ),
                )

    if case == "native":
        from kotekomi_application.hybrid_document_orchestration import (
            HybridParagraphContextPacket,
            HybridParagraphWork,
        )

        observed_hp1 = len(inputs)

        def prior_variant(work: HybridParagraphWork) -> HybridParagraphContextPacket | None:
            return (
                HybridParagraphContextPacket(
                    work_input_fingerprint=work.input_fingerprint,
                    semantic_packet_sha256="a" * 64,
                )
                if work.ordinal == 0
                else None
            )

        for callback in (None, prior_variant):
            retry_err = StringIO()
            retry = ingestion_workflow.run_user_ingestion(
                config_path=config,
                source_file_path=PDF_FIXTURE,
                source_url="https://example.test/authored-quote-context",
                stdout=StringIO(),
                stderr=retry_err,
                paragraph_context_packet=callback,
            )
            assert retry.code == 0, retry_err.getvalue()
            with sqlite_ledger_transaction(tmp_path / "state/kotekomi.db", create=False) as ledger:
                assert retry.run is not None
                a, b, c = load_committed_paragraph_receipts(retry.run.id, ledger, archive)
                assert c.receipt == third.receipt
                assert a.receipt.stages[0].output_id == first.receipt.stages[0].output_id
                assert b.receipt.stages[0].output_id == second.receipt.stages[0].output_id
                assert b.receipt.context_packet is not None
                assert b.receipt.context_packet.authored_quote is not None
                assert b.receipt.context_packet.authored_quote.prior_receipt_id == a.receipt.id
                if callback is None:
                    assert (a.receipt, b.receipt) == (first.receipt, second.receipt)
                else:
                    assert a.receipt.id != first.receipt.id and b.receipt.id != second.receipt.id
                    assert b.receipt.input_fingerprint == second.receipt.input_fingerprint
                prefix = read_committed_graph_prefix(retry.run.id, ledger, archive)
                assert len(prefix.deltas) == 3 and not ledger.list_assertions()
                assert (
                    rejected_quote is not None
                    and ledger.get_proposed_change(rejected_quote.id) == rejected_quote
                )
                assert not any(
                    row.review_status is ReviewStatus.PENDING
                    and isinstance(lineage := row.proposed_json.get("hybrid_lineage"), dict)
                    and "authored_quote_complete_proposition_id" in lineage
                    for row in ledger.list_proposed_changes()
                )
                if callback is not None:
                    # Genuine alternative prior variant is not the prior plan
                    # actually bound by the original quote assertion.
                    from kotekomi_application.document_entity_reconciliation import (
                        build_document_entity_reconciliation_preview,
                        build_reconciled_document_proposal_plan,
                    )
                    from kotekomi_application.hybrid_standing_facts import StandingFactPlan

                    prior_plan = a.stage_outputs[HybridStageId.HP10_STANDING_FACTS]
                    original_prior = first.stage_outputs[HybridStageId.HP10_STANDING_FACTS]
                    original_quote_plan = second.stage_outputs[HybridStageId.HP10_STANDING_FACTS]
                    future_plan = third.stage_outputs[HybridStageId.HP10_STANDING_FACTS]
                    assert isinstance(prior_plan, StandingFactPlan) and isinstance(
                        original_prior, StandingFactPlan
                    )
                    assert isinstance(original_quote_plan, StandingFactPlan) and isinstance(
                        future_plan, StandingFactPlan
                    )
                    assert prior_plan.id != original_prior.id
                    mismatched = (prior_plan, original_quote_plan, future_plan)
                    mismatch_preview = build_document_entity_reconciliation_preview(
                        mismatched, ledger
                    )
                    with pytest.raises(
                        ValueError, match="HP-9 authored quote lacks its exact prior paragraph plan"
                    ):
                        build_reconciled_document_proposal_plan(
                            mismatch_preview, mismatched, ledger
                        )
        assert len(inputs) == observed_hp1
        assert len(quote_support_calls) == 2


def _fresh_review_cli(
    journey: Journey, action: str, *options: str
) -> subprocess.CompletedProcess[str]:
    return _fresh_review_command(
        journey, action, "--run", journey.run_id, "--event", journey.event_id, *options
    )


def _fresh_review_command(
    journey: Journey, action: str, *options: str
) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [
            str(Path(sys.executable).with_name("kotekomi")),
            "--config",
            str(journey.config),
            "review",
            action,
            *options,
        ],
        capture_output=True,
        text=True,
        check=False,
    )


@pytest.mark.parametrize(
    "case",
    [
        pytest.param(
            Quotation(
                build.SOURCE,
                build._tokens(),
                "build",
                build.SUBJECT,
                "build",
                "build",
                "build_upon",
                build.OBJECT,
            ),
            id="build-upon",
        ),
        pytest.param(
            Quotation(
                plan.SOURCE,
                plan._tokens(),
                "harnessing",
                plan.SUBJECT,
                "is",
                "be",
                "be",
                plan.OBJECT,
            ),
            id="plan-description",
        ),
        pytest.param(
            Quotation(
                collaboration.SOURCE,
                collaboration._tokens(),  # pyright: ignore[reportPrivateUsage]
                "step",
                collaboration.SUBJECT,
                "is",
                "be",
                "be",
                collaboration.OBJECT,
            ),
            id="collaboration-statement",
        ),
    ],
)
def test_reviewed_quotation_carries_value_and_speaker_into_pending_proposal(
    case: Quotation,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    install_ingestion_fixtures(
        monkeypatch, analyzer=QuotationAnalyzer(case), event_verb=case.trigger
    )
    journey = Journey(tmp_path)
    journey.prepare()

    def parser(_config: DoclingPdfParserConfig) -> QuotationPdfParser:
        return QuotationPdfParser(case.source)

    monkeypatch.setattr(ingestion_workflow, "DoclingPdfParser", parser)
    stderr = StringIO()
    ingest = run_ingestion_workflow(
        config_path=journey.config,
        source_file_path=PDF_FIXTURE,
        analyzer=QuotationAnalyzer(case),
        source_url="https://example.test/quotation",
        stdout=StringIO(),
        stderr=stderr,
    )
    assert ingest.ingestion_code == 0, stderr.getvalue()
    assert ingest.ingestion_run_id is not None
    journey.run_id = ingest.ingestion_run_id
    for record in ingest.composition_records:
        journey.event_id = record.event_id
        packet = journey.packet()
        if packet.source_text[packet.trigger_start : packet.trigger_end] == case.trigger:
            break
    else:
        pytest.fail(f"The fixture did not generate a {case.trigger} Event: {stderr.getvalue()}")

    quote = packet.continued_quote
    assert quote is not None
    assert quote.speaker.text == "Jamie Gade"
    assert packet.subject_text == case.subject
    assert packet.object_text == case.complement
    assert packet.time_qualifier_text is None
    assert packet.subject_start is not None
    # Start with a fixture-only accepted occurrence at the captured name.
    speaker_start = case.source.index("Jamie Gade")
    assert quote.speaker.start == speaker_start
    assert quote.speaker.end == speaker_start + len("Jamie Gade")
    speaker_target = EvidenceTarget(
        id="etg_quoted_speaker",
        source_id=packet.source_id,
        document_id=packet.document_id,
        representation_id=packet.representation_id,
        text_view_id=packet.text_view_id,
        text_view_digest=packet.text_view_digest,
        start_char=packet.node_start_char + quote.speaker.start,
        end_char=packet.node_start_char + quote.speaker.end,
        exact_text=quote.speaker.text,
        normalization_policy="utf8_identity_v1",
        node_ids=(packet.paragraph_node_id,),
    )
    decision = QuotedSubjectDecision(
        text=case.subject,
        start=packet.subject_start,
        reporter_occurrence_id="ioc_jamie_gade",
        predicate=case.predicate,
        source_authority=SourceAuthority.SECONDARY,
        reviewer="operator",
    )

    def decide(choice: QuotedSubjectDecision = decision):
        return record_review_decision(
            ledger_path=journey.ledger,
            archive_path=journey.archive,
            ingestion_run_id=journey.run_id,
            event_id=journey.event_id,
            decision=choice,
            now=NOW,
        )

    with pytest.raises(EventConstructionReviewError, match="accepted occurrence"):
        decide()

    def queued_quote() -> dict[str, object]:
        queue = _fresh_review_command(journey, "list", "--run", journey.run_id, "--format", "json")
        assert queue.returncode == 0, queue.stderr
        (readiness,) = (
            item["event_review"]
            for item in json.loads(queue.stdout)["items"]
            if item.get("event_review", {}).get("event_id") == journey.event_id
        )
        return readiness

    if case.trigger == "build":
        assert queued_quote()["blocker"] == "unresolved_reporter"
    with sqlite_ledger_transaction(journey.ledger) as repository:
        repository.save_actor(Actor(id="act_jamie_gade", name="Jamie Gade"))
        repository.save_evidence_target(speaker_target)
        repository.save_provenance_activity(
            ProvenanceActivity(
                id="prv_reviewed_speaker",
                activity_type="fixture_accepted_speaker",
                agent="operator",
                occurred_at=NOW,
            )
        )
        repository.save_identity_occurrence(
            IdentityOccurrence(
                id="ioc_jamie_gade",
                identity_id="act_jamie_gade",
                evidence_target_id=speaker_target.id,
                identity_kind=IdentityOccurrenceKind.ACTOR,
                provenance_activity_id="prv_reviewed_speaker",
            )
        )
        if case.trigger == "build":
            # An accepted Organization in the carrier is distinct from its quoted speaker.
            name = "Social Determinants of Health"
            start = packet.node_start_char + case.source.index(name)
            repository.save_organization(Organization(id="org_health_program", name=name))
            repository.save_evidence_target(
                speaker_target.model_copy(
                    update={
                        "id": "etg_carrier_organization",
                        "start_char": start,
                        "end_char": start + len(name),
                        "exact_text": name,
                    }
                )
            )
            repository.save_identity_occurrence(
                IdentityOccurrence(
                    id="ioc_health_program",
                    identity_id="org_health_program",
                    evidence_target_id="etg_carrier_organization",
                    identity_kind=IdentityOccurrenceKind.ORGANIZATION,
                    provenance_activity_id="prv_reviewed_speaker",
                )
            )
    historical = journey.copy_to(tmp_path / "unbound-quote") if case.trigger == "build" else None
    if case.trigger == "build":
        assert queued_quote()["status"] == "ready"
    base = ["--config", str(journey.config), "review"]
    event = ["--run", journey.run_id, "--event", journey.event_id]
    assert cli.main(base + ["event-packet"] + event) == 0
    offered = json.loads(capsys.readouterr().out)
    assert offered["trigger"]["text"] == case.trigger
    assert offered["quoted_reporter_occurrence_ids"] == [decision.reporter_occurrence_id]
    assert (
        cli.main(
            base
            + ["decide"]
            + event
            + [
                "--candidate-text",
                offered["subject"]["text"],
                "--candidate-start",
                str(offered["subject"]["start"]),
                "--reporter-occurrence",
                decision.reporter_occurrence_id,
                "--predicate",
                case.predicate,
                "--assertion-type",
                "reported_observation",
                "--source-authority",
                "secondary",
                "--attribution-basis",
                "quoted_statement",
                "--reviewer",
                "operator",
            ]
        )
        == 0
    )
    cli_review = json.loads(capsys.readouterr().out)
    if case.trigger == "step":
        # An exact accepted subject can contradict the review's non-entity value.
        conflict = journey.copy_to(tmp_path / "accepted-subject")
        with sqlite_ledger_transaction(conflict.ledger) as repository:
            approved = repository.get_event_construction_review(cli_review["id"])
            assert approved is not None
            repository.save_organization(Organization(id="org_public_health", name=case.subject))
            repository.save_provenance_activity(
                ProvenanceActivity(
                    id="prv_reviewed_subject",
                    activity_type="fixture_accepted_subject",
                    agent="operator",
                    output_ids=("org_public_health", "ioc_public_health_subject"),
                    occurred_at=NOW,
                )
            )
            repository.save_identity_occurrence(
                IdentityOccurrence(
                    id="ioc_public_health_subject",
                    identity_id="org_public_health",
                    evidence_target_id=approved.evidence_target_id,
                    identity_kind=IdentityOccurrenceKind.ORGANIZATION,
                    provenance_activity_id="prv_reviewed_subject",
                )
            )
        replay = _fresh_review_cli(conflict, "recompose")
        assert replay.returncode == 0, replay.stderr
        outcome = json.loads(replay.stdout)
        assert outcome["status"] == "held", outcome
        assert outcome["hold_reason"] == "unresolved_subject_identity"
        assert outcome["assertion_id"] is None
        assert conflict.assertion_proposals() == []
        with sqlite_ledger_transaction(conflict.ledger) as repository:
            assert repository.list_assertions() == ()
            assert repository.get_event_construction_review(approved.id) == approved

    def unexpected_reporter_resolution(*_args: object) -> None:
        raise AssertionError("A reviewed quotation must not rediscover its reporter")

    with monkeypatch.context() as scoped:
        scoped.setattr(
            decontextualization_composition, "_reporting_carrier", unexpected_reporter_resolution
        )
        assert cli.main(base + ["recompose"] + event) == 0
    composed = json.loads(capsys.readouterr().out)
    assert composed["status"] == "composed", composed
    assert composed["hold_reason"] is None
    assert composed["assertion_id"]
    assert composed["assertion_status"] == "proposed"
    assert composed["predicate"] == case.predicate
    assert offered["relation_label"] == case.relation_label
    proposals = journey.assertion_proposals()
    if case.trigger == "build":
        assert queued_quote()["status"] == "reviewed"
        assert journey.assertion_proposals() == proposals
    retry = _fresh_review_cli(journey, "recompose")
    assert retry.returncode == 0, retry.stderr
    assert json.loads(retry.stdout) == composed
    assert journey.assertion_proposals() == proposals
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_assertions() == ()
        (proposal,) = (
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("stable_label") == composed["assertion_id"]
        )
        assert proposal.review_status.value == "pending"
        assert proposal.proposed_json["record_type"] == "Assertion"
        record = proposal.proposed_json["record"]
        assert isinstance(record, dict)
        assert record["id"] == composed["assertion_id"]
        assert record["subject_value"] == case.subject
        assert record["relation_label"] == case.predicate
        assert record["object_value"] == case.complement
        assert record["attributed_to_id"] == "act_jamie_gade"
        assert record["attribution_basis"] == "quoted_statement"
        review = repository.get_event_construction_review(cli_review["id"])
        assert review is not None and review.quoted_reporter is not None
        assert review.token_artifact_sha256 == packet.token_artifact_sha256
        assert review.quoted_reporter.occurrence_id == decision.reporter_occurrence_id
        assert (
            repository.get_evidence_target(review.quoted_reporter.evidence_target_id)
            == speaker_target
        )
        assert record["evidence_target_ids"] == [review.statement_evidence_target_id]
        target = repository.get_evidence_target(review.statement_evidence_target_id)
        assert target is not None
        statement = f"{case.subject} {case.relation_text} {case.complement}"
        assert target.exact_text == statement
        assert target.start_char == packet.node_start_char + case.source.index(statement)
        assert target.end_char == target.start_char + len(statement)
        assert target.text_view_id == packet.text_view_id
        assert target.text_view_digest == packet.text_view_digest
        assert target.source_id == packet.source_id
        assert target.document_id == packet.document_id
        assert target.representation_id == packet.representation_id
        view = repository.get_text_view(packet.text_view_id)
        assert view is not None and view.text.encode() == case.source.encode()
        assert view.text[target.start_char : target.end_char] == statement
        assert view.text[speaker_target.start_char : speaker_target.end_char] == quote.speaker.text
        activity = repository.get_provenance_activity(review.provenance_activity_id)
        assert activity is not None
        assert activity.input_ids == (decision.reporter_occurrence_id, speaker_target.id)
        assert review.id in activity.output_ids
    if historical is not None:
        _assert_legacy_quote_renewal(journey, historical, packet, review, proposal)
    with pytest.raises(EventConstructionReviewError, match="exact offered quoted subject"):
        decide(replace(decision, start=decision.start + 1))
    with pytest.raises(EventConstructionReviewError, match="accepted occurrence"):
        decide(replace(decision, reporter_occurrence_id="ioc_unreviewed"))
    assert decide() == review
    assert journey.packet().existing_review_id == review.id
    assert review.subject_identity_id is None
    assert review.quoted_subject_value == case.subject
    result = journey.recompose()
    assert result.status is EventCompositionStatus.COMPOSED, result.hold_reason
    assert result.assertion is not None
    assert result.assertion.subject_value == case.subject
    assert result.assertion.object_value == case.complement
    assert result.assertion.attributed_to_id == "act_jamie_gade"
    assert result.assertion.attribution_basis is AttributionBasis.QUOTED_STATEMENT
    assert result.assertion.qualifiers["quoted_value_review_id"] == review.id
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert repository.list_assertions() == ()
        (proposal,) = (
            change
            for change in repository.list_proposed_changes()
            if change.proposed_json.get("record_type") == "Assertion"
        )
        edited = result.assertion.model_dump(mode="json")
        edited["attributed_to_id"] = "act_another_speaker"
        approval = ReviewProposedChangeInput(
            proposal.id,
            "operator",
            NOW,
            canonical_predicate=case.predicate,
            accepted_record_json=edited,
        )
        with pytest.raises(ValueError, match="differs from its review"):
            edit_proposed_change(approval, repository)
        edited["attributed_to_id"] = "act_jamie_gade"
        edited["qualifiers"] = {
            key: value
            for key, value in result.assertion.qualifiers.items()
            if key != "quoted_value_review_id"
        }
        with pytest.raises(ValueError, match="remove the quoted value review"):
            edit_proposed_change(approval, repository)
        assert repository.list_assertions() == ()


def _assert_legacy_quote_renewal(
    current: Journey,
    historical: Journey,
    packet: EventReviewPacket,
    review: EventConstructionReview,
    proposal: ProposedChange,
) -> None:
    assert review.quoted_reporter is not None and packet.subject_text is not None
    assert packet.subject_start is not None and packet.subject_end is not None
    # Reconstruct the pre-analysis-binding wire records in an isolated Ledger.
    digest = hashlib.sha256(
        json.dumps(
            [
                "quoted_subject_v1",
                packet.ingestion_run_id,
                packet.event_id,
                packet.text_view_id,
                packet.source_text_sha256,
                {
                    "start": packet.subject_start,
                    "end": packet.subject_end,
                    "text": packet.subject_text,
                },
                review.quoted_reporter.model_dump(mode="json"),
                review.predicate,
                review.source_authority.value,
            ],
            sort_keys=True,
        ).encode()
    ).hexdigest()
    legacy = review.model_copy(
        update={
            "id": "ecr_" + digest[:24],
            "provenance_activity_id": "prv_" + digest[:24],
            "token_artifact_sha256": None,
            "decision_sha256": digest,
        }
    )
    payload = json.loads(proposal.model_dump_json())["proposed_json"]
    payload["record"]["qualifiers"]["quoted_value_review_id"] = legacy.id
    key = f"assertion_proposal:{packet.event_id}:{digest}:{payload['stable_label']}"
    old = proposal.model_copy(
        update={
            "id": "pcg_" + hashlib.sha256(key.encode()).hexdigest()[:24],
            "proposed_json": payload,
        }
    )
    with (
        sqlite_ledger_transaction(current.ledger, create=False) as source,
        sqlite_ledger_transaction(historical.ledger) as ledger,
    ):
        for target_id in (legacy.evidence_target_id, legacy.statement_evidence_target_id):
            target = source.get_evidence_target(target_id)
            assert target is not None
            ledger.save_evidence_target(target)
        attempt = source.get_evidence_validation_attempt(
            payload["evidence_links"][0]["validation_attempt_id"]
        )
        assert attempt is not None
        ledger.save_evidence_validation_attempt(attempt)
        ledger.save_provenance_activity(
            ProvenanceActivity(
                id=legacy.provenance_activity_id,
                activity_type="review_quoted_subject",
                agent=legacy.reviewer,
                input_ids=(
                    review.quoted_reporter.occurrence_id,
                    review.quoted_reporter.evidence_target_id,
                ),
                output_ids=(
                    legacy.id,
                    legacy.evidence_target_id,
                    legacy.statement_evidence_target_id,
                ),
                occurred_at=legacy.created_at,
            )
        )
        ledger.save_event_construction_review(legacy)
    changed_control = historical.copy_to(historical.root / "analysis-without-proposal")
    with sqlite_ledger_transaction(historical.ledger) as ledger:
        ledger.save_proposed_change(old)
    outcome_path = Path("composition-outcomes") / f"{historical.event_id}.json"

    def saved(journey: Journey) -> tuple[bytes, bytes]:
        return journey.ledger.read_bytes(), (journey.state / outcome_path).read_bytes()

    before = historical.ledger.read_bytes()
    refused = _fresh_review_cli(historical, "recompose")
    assert refused.returncode == 2 and "predates token analysis binding" in refused.stderr
    assert historical.ledger.read_bytes() == before
    decide_args = (
        "--candidate-text",
        packet.subject_text,
        "--candidate-start",
        str(packet.subject_start),
        "--reporter-occurrence",
        review.quoted_reporter.occurrence_id,
        "--predicate",
        review.predicate,
        "--assertion-type",
        review.assertion_type.value,
        "--source-authority",
        review.source_authority.value,
        "--attribution-basis",
        review.attribution_basis.value,
        "--reviewer",
        review.reviewer,
    )
    changed = historical.copy_to(historical.root / "analysis-with-pending-proposal")
    artifact_path = Path("token-artifacts") / f"{packet.paragraph_node_id}.json"
    artifact = load_ingestion_token_artifact(
        historical.state / artifact_path, paragraph_text=packet.source_text
    )
    head = next(token for token in artifact.tokens if token.start == packet.trigger_start)
    dependent = next(
        token
        for token in artifact.tokens
        if token.head_token_id == head.token_id and token.dependency_relation == "punct"
    )
    # Isolate a polarity change while preserving the source bytes and argument spans.
    changed_analysis = artifact.model_copy(
        update={
            "tokens": tuple(
                token.model_copy(update={"dependency_relation": "neg"})
                if token == dependent
                else token
                for token in artifact.tokens
            ),
        }
    )
    for journey in (changed, changed_control):
        write_ingestion_token_artifact(journey.state / artifact_path, changed_analysis)
    control_decision = _fresh_review_cli(changed_control, "decide", *decide_args)
    assert control_decision.returncode == 0, control_decision.stderr
    control = _fresh_review_cli(changed_control, "recompose")
    assert control.returncode == 0, control.stderr
    (negated,) = changed_control.assertion_proposals()
    negated_record = negated.proposed_json["record"]
    assert isinstance(negated_record, dict)
    negated_qualifiers = negated_record["qualifiers"]
    assert isinstance(negated_qualifiers, dict) and negated_qualifiers["polarity"] == "negated"
    assert negated.proposed_json["stable_label"] != payload["stable_label"]
    changed_before = saved(changed)
    refusal = _fresh_review_cli(changed, "decide", *decide_args)
    assert (
        refusal.returncode == 2 and "differs from the historical quoted proposal" in refusal.stderr
    )
    assert saved(changed) == changed_before

    for close in (approve_proposed_change, reject_proposed_change):
        terminal = historical.copy_to(historical.root / close.__name__)
        with sqlite_ledger_transaction(terminal.ledger) as ledger:
            close(
                ReviewProposedChangeInput(
                    old.id,
                    "operator",
                    NOW,
                    reason="fixture decision",
                    canonical_predicate=review.predicate,
                ),
                ledger,
            )
        terminal_before = saved(terminal)
        refusal = _fresh_review_cli(terminal, "decide", *decide_args)
        assert refusal.returncode == 2 and "already closed" in refusal.stderr
        assert saved(terminal) == terminal_before

    renewal = _fresh_review_cli(historical, "decide", *decide_args)
    assert renewal.returncode == 0, renewal.stderr
    assert historical.assertion_proposals() == [old]
    duplicated = historical.copy_to(historical.root / "already-duplicated")
    with sqlite_ledger_transaction(duplicated.ledger) as ledger:
        ledger.save_proposed_change(proposal)
    for close in (approve_proposed_change, reject_proposed_change):
        closed_duplicate = duplicated.copy_to(duplicated.root / close.__name__)
        with sqlite_ledger_transaction(closed_duplicate.ledger) as ledger:
            close(
                ReviewProposedChangeInput(
                    old.id,
                    "operator",
                    NOW,
                    reason="fixture decision",
                    canonical_predicate=review.predicate,
                ),
                ledger,
            )
            terminal_proposal = ledger.get_proposed_change(old.id)
            accepted = ledger.list_assertions()
        assert terminal_proposal is not None
        if close is reject_proposed_change:
            incompatible = closed_duplicate.copy_to(closed_duplicate.root / "different-claim")
            altered_payload = json.loads(proposal.model_dump_json())["proposed_json"]
            altered_payload["record"]["qualifiers"]["polarity"] = "negated"
            with sqlite_ledger_transaction(incompatible.ledger) as ledger:
                ledger.save_proposed_change(
                    proposal.model_copy(update={"proposed_json": altered_payload})
                )
            before = saved(incompatible)
            refused = _fresh_review_cli(incompatible, "recompose")
            assert refused.returncode == 2 and "conflicts with the closed" in refused.stderr
            assert saved(incompatible) == before
        replay = _fresh_review_cli(closed_duplicate, "recompose")
        assert replay.returncode == 0, replay.stderr
        outcome = json.loads(replay.stdout)
        assert outcome["status"] == "held", outcome
        assert outcome["hold_reason"] == "historical_proposal_already_closed"
        assert outcome["assertion_id"] is None
        with sqlite_ledger_transaction(closed_duplicate.ledger) as ledger:
            assert ledger.get_proposed_change(old.id) == terminal_proposal
            assert ledger.list_assertions() == accepted
            retired_duplicate = ledger.get_proposed_change(proposal.id)
            assert retired_duplicate is not None and retired_duplicate == proposal.model_copy(
                update={
                    "review_status": ReviewStatus.SUPERSEDED,
                    "updated_at": retired_duplicate.updated_at,
                }
            )
            (transition,) = (
                activity
                for activity in ledger.list_provenance_activities()
                if activity.activity_type == "proposed_change_superseded"
            )
            assert transition.input_ids == (proposal.id, old.id)
            assert transition.output_ids == (proposal.id,)
        assert all(
            item.review_status is not ReviewStatus.PENDING
            for item in closed_duplicate.assertion_proposals()
        )
        before = saved(closed_duplicate)
        retry = _fresh_review_cli(closed_duplicate, "recompose")
        assert retry.returncode == 0 and retry.stdout == replay.stdout
        assert saved(closed_duplicate) == before

    edit_path = historical.root / "accepted-record.json"
    edit_path.write_text(
        json.dumps(json.loads((current.state / outcome_path).read_bytes())["assertion"])
    )
    for journey in (historical, duplicated):
        replay = _fresh_review_cli(journey, "recompose")
        assert replay.returncode == 0, replay.stderr
        assert json.loads(replay.stdout)["status"] == "composed"
        with sqlite_ledger_transaction(journey.ledger) as ledger:
            assert ledger.get_event_construction_review(legacy.id) == legacy
            renewed = ledger.get_event_construction_review(review.id)
            assert (
                renewed is not None
                and renewed.token_artifact_sha256 == packet.token_artifact_sha256
            )
            retired = ledger.get_proposed_change(old.id)
            assert retired is not None and retired == old.model_copy(
                update={
                    "review_status": ReviewStatus.SUPERSEDED,
                    "updated_at": retired.updated_at,
                }
            )
            replacement = ledger.get_proposed_change(proposal.id)
            assert replacement is not None and replacement.proposed_json == proposal.proposed_json
            if journey is duplicated:
                assert replacement == proposal
            assert ledger.list_assertions() == ()
            (transition,) = (
                activity
                for activity in ledger.list_provenance_activities()
                if activity.activity_type == "proposed_change_superseded"
            )
            assert transition.input_ids == (old.id, replacement.id)
            assert transition.output_ids == (old.id,)
        proposals = journey.assertion_proposals()
        assert [item for item in proposals if item.review_status is ReviewStatus.PENDING] == [
            replacement
        ]
        before = journey.ledger.read_bytes()
        for action, options in (
            ("approve", ("--canonical-predicate", review.predicate)),
            ("reject", ("--reason", "fixture decision")),
            ("edit", ("--accepted-record-json", str(edit_path))),
        ):
            refusal = _fresh_review_command(
                journey, action, "--proposed-change-id", old.id, "--reviewer", "operator", *options
            )
            assert refusal.returncode == 2 and "ProposedChange is not pending:" in refusal.stderr
            assert journey.ledger.read_bytes() == before
        retry = _fresh_review_cli(journey, "recompose")
        assert retry.returncode == 0 and retry.stdout == replay.stdout
        assert journey.ledger.read_bytes() == before


def _assert_rejected_speaker_replays(
    journey: Journey,
    packet: EventReviewPacket,
    occurrence: IdentityOccurrence,
    speaker: EvidenceTarget,
) -> None:
    """Exercise invalid stored bindings on a disposable copy of the completed replay."""
    copy = journey.copy_to(journey.root / "refused-review")
    outcome = copy.state / "composition-outcomes" / f"{copy.event_id}.json"

    def refuse(error: str, action: str = "recompose", *options: str) -> None:
        before = copy.ledger.read_bytes(), outcome.read_bytes()
        result = _fresh_review_cli(copy, action, *options)
        assert result.returncode == 2, (result.stdout, result.stderr)
        assert error in result.stderr
        assert (copy.ledger.read_bytes(), outcome.read_bytes()) == before

    with sqlite_ledger_transaction(copy.ledger) as repository:
        view = repository.get_text_view(speaker.text_view_id)
        assert view is not None and view.text.count(speaker.exact_text) == 2
        header_start = view.text.index(speaker.exact_text)
        assert header_start + len(speaker.exact_text) <= speaker.start_char
        header = speaker.model_copy(
            update={
                "id": "etg_same_name_header",
                "start_char": header_start,
                "end_char": header_start + len(speaker.exact_text),
            }
        )
        repository.save_evidence_target(header)
        repository.save_actor(Actor(id="act_homonym", name=speaker.exact_text))
        other = occurrence.model_copy(
            update={"id": "ioc_competing_speaker", "identity_id": "act_homonym"}
        )
        repository.save_identity_occurrence(other)
    assert packet.subject_text is not None and packet.subject_start is not None
    refuse(
        "records a different decision or source binding",
        "decide",
        "--candidate-text",
        packet.subject_text,
        "--candidate-start",
        str(packet.subject_start),
        "--reporter-occurrence",
        other.id,
        "--predicate",
        "build_upon",
        "--assertion-type",
        "reported_observation",
        "--source-authority",
        "secondary",
        "--attribution-basis",
        "quoted_statement",
        "--reviewer",
        "operator",
    )
    proposals = copy.assertion_proposals()
    replay = _fresh_review_cli(copy, "recompose")
    assert replay.returncode == 0, replay.stderr
    assert json.loads(replay.stdout)["status"] == "composed"
    assert copy.assertion_proposals() == proposals
    artifact_path = copy.state / "token-artifacts" / f"{packet.paragraph_node_id}.json"
    artifact = load_ingestion_token_artifact(artifact_path, paragraph_text=packet.source_text)
    original_bytes = artifact_path.read_bytes()
    write_ingestion_token_artifact(
        artifact_path, artifact.model_copy(update={"analyzer_identity": "different-analysis"})
    )
    refuse("Reviewed token analysis has changed")
    artifact_path.write_bytes(original_bytes)

    # Simulate broken persisted references without changing the approved review or proposal.
    for changes, error in (
        ({"evidence_target_id": header.id}, "exact quoted speaker"),
        ({"identity_id": other.identity_id}, "reviewed speaker no longer matches"),
        ({"identity_id": "act_missing"}, "no accepted identity"),
    ):
        with sqlite3.connect(copy.ledger) as connection:
            connection.execute(
                "UPDATE identity_occurrences SET payload_json = ? WHERE id = ?",
                (occurrence.model_copy(update=changes).model_dump_json(), occurrence.id),
            )
        refuse(error)
    with sqlite3.connect(copy.ledger) as connection:
        connection.execute("DELETE FROM identity_occurrences WHERE id = ?", (occurrence.id,))
    refuse("exact quoted speaker")


def test_incremental_briefing_publishes_approved_quotation_with_bound_speaker(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    """Exercise the real PDF, review commands and a fresh Briefing process."""
    monkeypatch.setenv("HF_HUB_OFFLINE", "1")
    monkeypatch.setenv("HF_HUB_DISABLE_IMPLICIT_TOKEN", "1")
    case = Quotation(
        build.SOURCE,
        build._tokens(),
        "build",
        build.SUBJECT,
        "build",
        "build",
        "build_upon",
        build.OBJECT,
    )
    # The two public PDF captures differ at these four reviewed delimiters.
    # Other characters and punctuation must match the complete quotation fixture.
    delimiters = {position for position, char in enumerate(case.source) if char == "'"}
    assert len(delimiters) == 4
    double_quoted = "".join(
        '"' if position in delimiters else char for position, char in enumerate(case.source)
    )
    analyzer = QuotationAnalyzer(case, reviewed_surfaces=(double_quoted,))
    install_ingestion_fixtures(
        monkeypatch, analyzer=analyzer, subjects=("Jamie Gade",), event_verb=("said", "build")
    )
    original_propose = _FixtureMentionProposer.propose

    def propose(
        proposer: _FixtureMentionProposer, proposal_input: MentionProposalInput
    ) -> MentionProposalBatch:
        if "Jamie Gade" in proposal_input.source_segments[0].exact_text:
            return named_mentions(("Jamie Gade",), proposal_input)
        return original_propose(proposer, proposal_input)

    monkeypatch.setattr(_FixtureMentionProposer, "propose", propose)
    journey = Journey(tmp_path)
    journey.prepare()
    stderr = StringIO()
    ingest = run_ingestion_workflow(
        config_path=journey.config,
        source_file_path=PDF_FIXTURE,
        analyzer=analyzer,
        source_url="https://example.test/quotation",
        stdout=StringIO(),
        stderr=stderr,
    )
    assert ingest.ingestion_code == 0, stderr.getvalue()
    assert ingest.ingestion_run_id
    journey.run_id = ingest.ingestion_run_id
    base = ["--config", str(journey.config)]
    packets: dict[str, EventReviewPacket] = {}
    for outcome in ingest.composition_records:
        journey.event_id = outcome.event_id
        packet = journey.packet()
        trigger = packet.source_text[packet.trigger_start : packet.trigger_end]
        if trigger in ("said", "build"):
            packets[trigger] = packet
            if len(packets) == 2:
                break

    def review_command(action: str, event_id: str, *options: str) -> dict[str, Any]:
        assert (
            cli.main(
                [
                    *base,
                    "review",
                    action,
                    "--run",
                    journey.run_id,
                    "--event",
                    event_id,
                    *options,
                ]
            )
            == 0
        )
        return json.loads(capsys.readouterr().out)

    def decide(
        event_id: str, text: str, start: int, predicate: str, basis: str, *options: str
    ) -> dict[str, Any]:
        return review_command(
            "decide",
            event_id,
            "--candidate-text",
            text,
            "--candidate-start",
            str(start),
            "--predicate",
            predicate,
            "--assertion-type",
            "reported_observation",
            "--source-authority",
            "secondary",
            "--attribution-basis",
            basis,
            "--reviewer",
            "operator",
            *options,
        )

    said = packets["said"]
    speaker_name = "Jamie Gade"
    speaker_start = said.trigger_end + 1
    assert said.source_text[said.trigger_start : speaker_start + len(speaker_name)] == (
        f"said {speaker_name}"
    )
    speaker_absolute = said.node_start_char + speaker_start
    decide(
        said.event_id,
        "Jamie Gade",
        speaker_start,
        "say",
        "direct_document",
        "--identity-kind",
        "actor",
        "--identity",
        "new:Jamie Gade",
    )
    with sqlite_ledger_transaction(journey.ledger) as repository:
        (occurrence,) = repository.list_identity_occurrences()
        speaker = repository.get_evidence_target(occurrence.evidence_target_id)
        actor = repository.get_actor(occurrence.identity_id)
    assert actor is not None and actor.name == "Jamie Gade"
    assert speaker is not None
    assert (speaker.start_char, speaker.end_char, speaker.exact_text) == (
        speaker_absolute,
        speaker_absolute + len(speaker_name),
        speaker_name,
    )

    quote = packets["build"]
    journey.event_id = quote.event_id
    offered = review_command("event-packet", quote.event_id)
    assert offered["quoted_reporter_occurrence_ids"] == [occurrence.id]
    decide(
        quote.event_id,
        offered["subject"]["text"],
        offered["subject"]["start"],
        "build_upon",
        "quoted_statement",
        "--reporter-occurrence",
        occurrence.id,
    )
    composed = review_command("recompose", quote.event_id)
    assert composed["status"] == "composed" and composed["hold_reason"] is None, composed
    retry = _fresh_review_cli(journey, "recompose")
    assert retry.returncode == 0, retry.stderr
    assert json.loads(retry.stdout) == composed
    (proposal,) = journey.assertion_proposals()
    assert proposal.review_status.value == "pending"
    with sqlite_ledger_transaction(journey.ledger) as repository:
        (raw_blob,) = repository.list_raw_blobs()
        assert repository.list_assertions() == ()
    archive_bytes = LocalArchiveStore(journey.archive).read_raw_source(raw_blob.id)
    assert archive_bytes == PDF_FIXTURE.read_bytes()
    _assert_rejected_speaker_replays(journey, quote, occurrence, speaker)

    def briefing(title: str, *options: str) -> Briefing:
        completed = subprocess.run(
            [
                str(Path(sys.executable).with_name("kotekomi")),
                *base,
                "briefing",
                "generate",
                "--title",
                title,
                *options,
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert completed.returncode == 0, completed.stderr
        with sqlite_ledger_transaction(journey.ledger) as repository:
            (result,) = (item for item in repository.list_briefings() if item.title == title)
        return result

    baseline = briefing("Pending quotation")
    assert actor.id in baseline.actor_ids
    assert actor.updated_at < baseline.generated_at
    assert not baseline.assertion_ids
    expected_statement = f"{build.SUBJECT} build {build.OBJECT}"
    archive = LocalArchiveStore(journey.archive)
    assert expected_statement not in archive.read_briefing_markdown(baseline.id)
    assert (
        cli.main(
            [
                *base,
                "review",
                "approve",
                "--proposed-change-id",
                proposal.id,
                "--reviewer",
                "operator",
                "--canonical-predicate",
                "build_upon",
            ]
        )
        == 0
    )
    with sqlite_ledger_transaction(journey.ledger) as repository:
        (assertion,) = repository.list_assertions()
        (statement_id,) = assertion.evidence_target_ids
        statement = repository.get_evidence_target(statement_id)
        accepted = repository.list_accepted_canonical_records()
        reviews = repository.list_event_construction_reviews()
        occurrences = repository.list_identity_occurrences()
    assert assertion.id == composed["assertion_id"]
    assert assertion.attributed_to_id == actor.id
    assert assertion.epistemic_scope.value == "source_report"
    assert statement is not None
    assert quote.source_text.count(expected_statement) == 1
    statement_start = quote.node_start_char + quote.source_text.index(expected_statement)
    assert (statement.start_char, statement.end_char, statement.exact_text) == (
        statement_start,
        statement_start + len(expected_statement),
        expected_statement,
    )

    published = briefing("Approved quotation", "--previous-briefing-id", baseline.id)
    assert published.previous_briefing_id == baseline.id
    assert published.assertion_ids == (assertion.id,)
    markdown = archive.read_briefing_markdown(published.id)
    registry = read_briefing_citation_registry(briefing_id=published.id, archive_store=archive)
    (citation,) = (item for item in registry.citations if item.assertion_ids == (assertion.id,))
    claim = f"Source report: Jamie Gade said, “{expected_statement}”."
    changed = markdown.split("## What Changed", 1)[1].split("## Judgment Basis", 1)[0]
    assert markdown.count(expected_statement) == 1, markdown
    assert f"{claim}[{citation.number}]" in changed
    assert "Quotation attributed to Jamie Gade. See What Changed." in markdown
    assert "build upon upon" not in markdown
    assert published.actor_ids == (actor.id,)
    assert citation.summary == claim
    assert citation.actor_ids == (actor.id,)
    assert citation.source_ids == (statement.source_id,)
    assert citation.document_ids == (statement.document_id,)
    with sqlite_ledger_transaction(journey.ledger) as repository:
        assert citation.evidence_target_ids == tuple(sorted((speaker.id, statement.id)))
        assert repository.get_evidence_target(speaker.id) == speaker
        assert repository.get_evidence_target(statement.id) == statement
        assert repository.list_accepted_canonical_records() == accepted
        assert repository.list_event_construction_reviews() == reviews
        assert repository.list_identity_occurrences() == occurrences
