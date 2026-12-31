"""Application-owned ingestion dependency-token artifact contract (R20).

The artifact binds one paragraph's ordered dependency tokens to its
representation, TextView, paragraph node and range, source-text digest, and
analyzer identity. The Analysis stage owns the artifact shape and its
validation. Persistence implements ``TokenArtifactWriter`` outside this layer.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Annotated, Literal, Protocol, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.event_entity_connections import (
    EventEntityLinguisticToken,
    event_entity_linguistic_evidence_from_trace,
)
from kotekomi_application.extraction_stage_trace import ExtractionStageStatus, ExtractionStageTrace
from kotekomi_application.linguistic_analysis import (
    LinguisticAnalysis,
    LinguisticAnalyzerIdentity,
    LinguisticToken,
    UniversalPartOfSpeech,
)

_SHA256 = r"^[a-f0-9]{64}$"


class IngestionTokenArtifact(BaseModel):
    """One paragraph's pinned dependency tokens and their source bindings."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    schema_version: Literal["r20_ingestion_token_artifact_v1"] = "r20_ingestion_token_artifact_v1"
    representation_id: Annotated[str, Field(min_length=1)]
    text_view_id: Annotated[str, Field(min_length=1)]
    paragraph_node_id: Annotated[str, Field(min_length=1)]
    node_start_char: Annotated[int, Field(ge=0)]
    node_end_char: Annotated[int, Field(gt=0)]
    source_text_sha256: Annotated[str, Field(pattern=_SHA256)]
    analyzer_identity: Annotated[str, Field(min_length=1)]
    tokens: tuple[EventEntityLinguisticToken, ...]

    @model_validator(mode="after")
    def validate_contract(self) -> Self:
        if self.node_end_char <= self.node_start_char:
            raise ValueError("Token artifact paragraph range must be nonempty.")
        if not self.tokens:
            raise ValueError("Token artifact requires at least one token.")
        token_ids = tuple(token.token_id for token in self.tokens)
        if token_ids != tuple(f"t{ordinal}" for ordinal in range(1, len(self.tokens) + 1)):
            raise ValueError("Token artifact tokens must be complete and ordered.")
        for prior, current in zip(self.tokens, self.tokens[1:], strict=False):
            if current.start < prior.start:
                raise ValueError("Token artifact tokens must use source order.")
        return self


class TokenArtifactWriter(Protocol):
    """Port that persists one validated token artifact outside the Application Layer."""

    def write(self, artifact: IngestionTokenArtifact) -> None: ...


def load_ingestion_token_artifact(
    path: Path,
    *,
    paragraph_text: str,
) -> IngestionTokenArtifact:
    """Load and validate one token artifact against the authoritative paragraph."""
    artifact = IngestionTokenArtifact.model_validate_json(path.read_bytes())
    if hashlib.sha256(paragraph_text.encode()).hexdigest() != artifact.source_text_sha256:
        raise ValueError("Token artifact source digest does not match the paragraph.")
    for token in artifact.tokens:
        if token.end > len(paragraph_text):
            raise ValueError("Token artifact coordinate lies outside the paragraph.")
        if paragraph_text[token.start : token.end] != token.text:
            raise ValueError("Token artifact token text does not match its coordinates.")
    return artifact


def ingestion_token_artifact_digest(artifact: IngestionTokenArtifact) -> str:
    """Return one stable digest over the artifact's binding and tokens."""
    payload = artifact.model_dump(mode="json")
    return hashlib.sha256(
        json.dumps(payload, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()
    ).hexdigest()


def replay_whole_paragraph_analysis(
    *,
    source_text: str,
    traces: tuple[ExtractionStageTrace, ...],
    event_segment_ids: frozenset[str],
    expected_identity: LinguisticAnalyzerIdentity,
) -> LinguisticAnalysis | None:
    """Carry the exact already-executed whole-source input, never join segment parses.

    The caller supplies validated HP4 traces for this paragraph. A legitimate
    input/profile difference is a cache miss. A corrupt matching trace is an
    authority failure rather than an excuse to silently run the model again.
    """
    digest = hashlib.sha256(source_text.encode()).hexdigest()
    exact = tuple(
        trace
        for trace in traces
        if trace.stage_id == "linguistic_analysis"
        and trace.status is ExtractionStageStatus.COMPLETED
        and trace.source_text_sha256 == digest
    )
    if not exact:
        return None
    if len(exact) != 1:
        raise ValueError("Paragraph has competing whole-source linguistic traces.")
    (trace,) = exact
    evidence = event_entity_linguistic_evidence_from_trace(trace, source_text=source_text)
    identity = LinguisticAnalyzerIdentity(
        evidence.producer_id,
        evidence.model_id,
        evidence.model_version,
        evidence.resource_identity,
        evidence.native_metadata_policy,
    )
    if (
        trace.input.get("source_copy_text") != source_text
        or event_segment_ids != frozenset((evidence.source_segment_id,))
        or identity != expected_identity
    ):
        return None
    return LinguisticAnalysis(
        source_text_sha256=digest,
        producer_id=identity.producer_id,
        model_id=identity.model_id,
        model_version=identity.model_version,
        resource_identity=identity.resource_identity,
        native_metadata_policy=identity.native_metadata_policy,
        tokens=tuple(
            LinguisticToken(
                token_id=token.token_id,
                sentence_id=token.sentence_id,
                text=token.text,
                start=token.start,
                end=token.end,
                lemma=token.lemma,
                part_of_speech=UniversalPartOfSpeech(token.part_of_speech),
                dependency_relation=token.dependency_relation,
                head_token_id=token.head_token_id,
                xpos=token.xpos,
                ud_features=token.ud_features,
            )
            for token in evidence.tokens
        ),
    )
