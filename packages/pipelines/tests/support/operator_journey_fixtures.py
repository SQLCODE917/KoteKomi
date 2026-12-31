"""Deterministic fixtures for ingestion and operator journeys.

These fixtures supply external analyzer, linker, and model output only.
Ingestion, selection, composition, review acceptance, persistence, and replay run
through production code.
"""

# pyright: reportPrivateUsage=false

from __future__ import annotations

import hashlib
from collections.abc import Callable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any

import pytest
from kotekomi_application import (
    EntityLinkCandidate,
    EntityLinkCandidateKind,
    EntityLinkerEvidence,
    EntityLinkerIdentity,
    EntityLinkingBatch,
    EntityLinkingExecution,
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticToken,
    LinkedEntityClassEvidence,
    ModelTaskRequest,
    ModelTaskResponse,
    UniversalPartOfSpeech,
)
from kotekomi_application.event_construction_review import EventConstructionDecisionInput
from kotekomi_application.held_event_construction import HeldEventChoice, HeldEventChoices
from kotekomi_application.hybrid_entity_grounding import (
    ContextualType,
    ExternalEntityClass,
    MentionTypeEvidence,
)
from kotekomi_application.ingestion_inspection import ParagraphInput
from kotekomi_application.mention_proposer import (
    MentionProposal,
    MentionProposalBatch,
    MentionProposalInput,
)
from kotekomi_application.predicate_argument_receipt import PredicateRoleInterval
from kotekomi_application.source_occurrences import source_occurrences
from kotekomi_pipelines.hybrid_document_ingestion import _FixtureLinguisticAnalyzer
from kotekomi_pipelines.replay_reader.transport import load_paragraph_inputs

from packages.adapters.tests.pdf_press_release_capture import press_release_capture

VERB = "share"
SUBJECT = "HealthyJoCo"
OBJECT = "Plan"
PDF_FIXTURE = (
    Path(__file__).resolve().parents[3]
    / "adapters"
    / "tests"
    / "fixtures"
    / "pdf"
    / "2025-community-health-improvement-plan-press-release.pdf"
)


def load_release_share_paragraph(ledger_path: Path, archive_path: Path) -> ParagraphInput:
    paragraphs = load_paragraph_inputs(ledger_path, archive_path)
    assert paragraphs
    bundle = paragraphs[0].bundle
    assert bundle is not None
    expected = press_release_capture(bundle.representation.parser_version).iowa_paragraph_sha256
    (target,) = (
        paragraph
        for paragraph in paragraphs
        if hashlib.sha256(paragraph.text.encode()).hexdigest() == expected
    )
    assert target.representation_id == bundle.representation.id
    return target


def write_fixture_ingestion_config(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    state = root / "state"
    config = root / "kotekomi.toml"
    config.write_text(
        f'ledger_path = "{(state / "kotekomi.db").as_posix()}"\n'
        f'archive_path = "{(state / "archive").as_posix()}"\n'
        'runtime_profile = "fixture"\n'
        "[processing]\n"
        'representation_policy_version = "deposited-source-v1"\n',
        encoding="utf-8",
    )
    return config


@dataclass
class PredicateArgumentFixture:
    root: Path
    model_directory: Path
    cache_directory: Path
    batches: int = 0
    fail: bool = False

    def config_on(self) -> Path:
        path = write_fixture_ingestion_config(self.root)
        with path.open("a") as stream:
            stream.write(
                "[hanlp]\n"
                f'python_executable = "{(self.root / "python").as_posix()}"\n'
                f'model_directory = "{self.model_directory.as_posix()}"\n'
                f'hf_home = "{self.cache_directory.as_posix()}"\n'
            )
        return path


def install_predicate_argument_fixture(
    monkeypatch: pytest.MonkeyPatch,
    root: Path,
    frames: Callable[[tuple[str, ...]], tuple[tuple[PredicateRoleInterval, ...], ...]],
) -> PredicateArgumentFixture:
    """Only the specialist output is supplied; ordinary receipt/replay runs unchanged."""
    from kotekomi_adapters.hanlp_predicate_arguments import HanlpConfig
    from kotekomi_application.predicate_argument_receipt import (
        PredicateArgumentOutput,
        PredicateArgumentUnavailable,
    )
    from kotekomi_pipelines import hybrid_document_ingestion

    model, cache = root / "model", root / "hf"
    model.mkdir()
    cache.mkdir()
    for item in ("model.pt", "config.json", "srl_vocabs.json"):
        (model / item).write_bytes(b"fixture")
    (cache / "tokenizer.json").write_bytes(b"fixture")
    fixture = PredicateArgumentFixture(root, model, cache)

    class Specialist:
        def __init__(self, config: HanlpConfig) -> None:
            self.model_fingerprint = config.model_fingerprint

        def propose(
            self, windows: tuple[tuple[str, ...], ...]
        ) -> tuple[PredicateArgumentOutput, ...]:
            fixture.batches += 1
            if fixture.fail:
                raise PredicateArgumentUnavailable("fixture worker unavailable")
            return tuple(
                PredicateArgumentOutput(token_echo=window, frames=frames(window))
                for window in windows
            )

        def close(self) -> None:
            pass

    monkeypatch.setattr(hybrid_document_ingestion, "HanlpPredicateArgumentAdapter", Specialist)
    return fixture


class ChosenAnalyzer:
    """Deterministic analyzer: one verb root with a subject and an object."""

    producer_id = "operator-journey-analyzer"
    model_id = "operator-journey-analyzer-model"
    resource_identity = "f" * 64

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
            producer_id=self.producer_id,
            model_id=self.model_id,
            model_version="1",
            resource_identity=self.resource_identity,
            tokens=tuple(tokens),
        )


class ChosenEntityLinker:
    """Deterministic entity linker: one knowledge-base candidate for the subject."""

    def __init__(self, subjects: tuple[str, ...] = (SUBJECT,)) -> None:
        self.subjects = subjects
        self.identity = EntityLinkerIdentity(
            producer_id="operator-journey-linker",
            model_id="operator-journey-linker-model",
            model_revision="1",
            entity_set="operator-journey-entities",
            package_revision="1",
            resource_manifest_sha256="c" * 64,
            runtime_identity="fixture",
            timeout_seconds=1.0,
        )

    def link(self, request: Any) -> EntityLinkingExecution:
        evidences: list[EntityLinkerEvidence] = []
        for mention in request.mentions:
            if mention.text not in self.subjects:
                continue
            wikidata_id = f"Q{1000001 + self.subjects.index(mention.text)}"
            evidences.append(
                EntityLinkerEvidence(
                    candidate_id=mention.candidate_id,
                    returned_text=mention.text,
                    start=mention.start,
                    end=mention.end,
                    coarse_mention_type="ORGANIZATION",
                    candidates=(
                        EntityLinkCandidate(
                            rank=1,
                            kind=EntityLinkCandidateKind.KNOWLEDGE_BASE_ENTITY,
                            wikidata_id=wikidata_id,
                            wikipedia_title=mention.text,
                            label=mention.text,
                            score=0.93,
                        ),
                    ),
                    linked_entity_classes=LinkedEntityClassEvidence(
                        wikidata_id=wikidata_id,
                        classes=(ExternalEntityClass(class_id="Q5", label="human"),),
                    ),
                    type_evidence=MentionTypeEvidence(
                        predicted_types=(
                            ContextualType(
                                class_id="Q43229", label="organization", confidence=0.86
                            ),
                        ),
                        failed_class_check=True,
                    ),
                )
            )
        batch = EntityLinkingBatch(
            identity=self.identity,
            load_elapsed_ms=0,
            inference_elapsed_ms=0,
            evidences=tuple(evidences),
        )
        return EntityLinkingExecution(batch=batch, raw_output=batch.model_dump_json().encode())


def install_ingestion_analysis_fixtures(
    monkeypatch: pytest.MonkeyPatch,
    *,
    analyzer: ChosenAnalyzer,
    event_verb: str | tuple[str, ...] = VERB,
    subjects: tuple[str, ...] = (),
) -> None:
    """Supply deterministic analyzer and model responses for a fixture ingestion."""
    from kotekomi_pipelines import hybrid_document_ingestion
    from kotekomi_pipelines.model_runtime import FixtureModelTaskRuntime

    monkeypatch.setattr(hybrid_document_ingestion, "_FixtureLinguisticAnalyzer", lambda: analyzer)
    original = FixtureModelTaskRuntime.run_model_task
    verbs = (event_verb,) if isinstance(event_verb, str) else event_verb

    def patched(runtime: FixtureModelTaskRuntime, task: ModelTaskRequest) -> ModelTaskResponse:
        response = original(runtime, task)
        schema = task.execution_spec.schema_id
        rendered = task.rendered_input
        chosen: bytes | None = None
        if schema == "event_verb_role_text_v1" and any(verb.encode() in rendered for verb in verbs):
            chosen = b"E"
        elif schema == "event_binary_semantic_text_v1" and b"standing similarity" in rendered:
            chosen = b"N"
        elif schema == "event_binary_semantic_text_v1":
            chosen = b"Y"
        elif schema == "hybrid_mention_interpretation_text_v3" and any(
            b"candidate_text: " + name.encode() in rendered for name in subjects
        ):
            chosen = (
                b"referentiality: specific_entity\n"
                b"contextual_kind: organization\n"
                b"discourse_role: actor\n"
                b"support: s1\n"
            )
        if chosen is None:
            return response
        return ModelTaskResponse(raw_output=chosen, execution_receipt=response.execution_receipt)

    monkeypatch.setattr(FixtureModelTaskRuntime, "run_model_task", patched)


def install_ingestion_fixtures(
    monkeypatch: pytest.MonkeyPatch,
    *,
    subjects: tuple[str, ...] = (SUBJECT,),
    analyzer: ChosenAnalyzer | None = None,
    event_verb: str | tuple[str, ...] = VERB,
) -> None:
    """Install the operator-journey analyzer, linker, and model responses."""
    from kotekomi_pipelines.hybrid_document_ingestion import _RuntimeResources

    install_ingestion_analysis_fixtures(
        monkeypatch, analyzer=analyzer or ChosenAnalyzer(), event_verb=event_verb, subjects=subjects
    )
    monkeypatch.setattr(
        _RuntimeResources, "linker", property(lambda self: ChosenEntityLinker(subjects))
    )


def dependency_analysis(
    text: str, rows: list[tuple[str, str, str, int]], lemma: str
) -> LinguisticAnalysis:
    tokens: list[LinguisticToken] = []
    end = 0
    for i, (word, pos, dep, parent) in enumerate(rows, 1):
        start = text.index(word, end)
        end = start + len(word)
        tokens.append(
            LinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word,
                start=start,
                end=end,
                lemma=lemma if pos == "VERB" else word,
                part_of_speech=UniversalPartOfSpeech(pos),
                dependency_relation=dep,
                head_token_id=f"t{parent}" if parent else None,
            )
        )
    return LinguisticAnalysis(
        hashlib.sha256(text.encode()).hexdigest(),
        "fixture",
        "fixture",
        "1",
        "f" * 64,
        tuple(tokens),
    )


def named_mentions(
    names: tuple[str, ...], proposal_input: MentionProposalInput
) -> MentionProposalBatch:
    text = proposal_input.source_segments[0].exact_text
    return MentionProposalBatch(
        "fixture:1",
        "names",
        "1",
        (),
        0,
        0,
        tuple(
            MentionProposal(
                proposal_input.source_segments[0].label,
                n,
                text.index(n),
                text.index(n) + len(n),
                ("organization",),
                0.98,
            )
            for n in names
        ),
    )


def choose_held_fixture_subject(
    choices: HeldEventChoices, decision: EventConstructionDecisionInput
) -> HeldEventChoice:
    """Simulate explicit operator selection of the exact offered pending source identity."""
    matches = tuple(
        choice
        for choice in choices.pending_subject_identities
        if choice.identity_kind == decision.identity_kind
        and (
            choice.subject_reference_choice_id is not None
            and choice.subject_reference_choice_id == decision.subject_reference_choice_id
            or (choice.start, choice.end, choice.exact_text)
            == (decision.candidate_start, decision.candidate_end, decision.exact_text)
        )
    )
    assert len(matches) <= 1
    if matches:
        (choice,) = matches
        return HeldEventChoice(
            packet_sha256=choices.packet_sha256,
            decision=replace(
                decision,
                identity_decision="existing_identity",
                identity_name=None,
                existing_identity_id=choice.record_id,
            ),
            pending_subject_proposal_id=choice.proposal_id,
        )
    return HeldEventChoice(packet_sha256=choices.packet_sha256, decision=decision)
