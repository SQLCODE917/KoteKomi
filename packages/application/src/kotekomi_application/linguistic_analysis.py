"""Tool-neutral linguistic analysis contracts for exact source text."""

from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from kotekomi_domain.models import JsonValue
from pydantic import TypeAdapter

from kotekomi_application.context_planning import SourceCopyView, derive_source_copy_view
from kotekomi_application.extraction_stage_trace import (
    ExtractionStageStatus,
    ExtractionStageTrace,
    build_extraction_stage_trace,
)

_SHA256 = re.compile(r"^[a-f0-9]{64}$")
_LOCAL_TOKEN = re.compile(r"^t[1-9][0-9]*$")
_LOCAL_SENTENCE = re.compile(r"^s[1-9][0-9]*$")
NATIVE_TOKEN_METADATA_POLICY_ID = "linguistic_native_metadata_v1"


def validate_native_token_metadata(xpos: str | None, ud_features: str | None) -> None:
    """Preserve native tags literally, without treating them as semantic decisions."""
    if any(
        value is not None and (not value or any(c.isspace() for c in value))
        for value in (xpos, ud_features)
    ):
        raise ValueError("Linguistic native metadata must be non-empty single-token annotations.")


class UniversalPartOfSpeech(StrEnum):
    """Universal part-of-speech values exposed across the Adapter boundary."""

    ADJECTIVE = "ADJ"
    ADPOSITION = "ADP"
    ADVERB = "ADV"
    AUXILIARY = "AUX"
    COORDINATING_CONJUNCTION = "CCONJ"
    DETERMINER = "DET"
    INTERJECTION = "INTJ"
    NOUN = "NOUN"
    NUMERAL = "NUM"
    PARTICLE = "PART"
    PRONOUN = "PRON"
    PROPER_NOUN = "PROPN"
    PUNCTUATION = "PUNCT"
    SUBORDINATING_CONJUNCTION = "SCONJ"
    SYMBOL = "SYM"
    VERB = "VERB"
    OTHER = "X"


@dataclass(frozen=True)
class LinguisticAnalysisInput:
    """Exact source text submitted to one LinguisticAnalyzer."""

    source_text: str

    def __post_init__(self) -> None:
        if not self.source_text:
            raise ValueError("Linguistic analysis requires non-empty source text.")


@dataclass(frozen=True)
class LinguisticToken:
    """One fallible linguistic annotation over exact source characters."""

    token_id: str
    sentence_id: str
    text: str
    start: int
    end: int
    lemma: str
    part_of_speech: UniversalPartOfSpeech
    dependency_relation: str
    head_token_id: str | None
    xpos: str | None = None
    ud_features: str | None = None

    def __post_init__(self) -> None:
        validate_native_token_metadata(self.xpos, self.ud_features)
        if _LOCAL_TOKEN.fullmatch(self.token_id) is None:
            raise ValueError("LinguisticToken requires one ordered local ID.")
        if _LOCAL_SENTENCE.fullmatch(self.sentence_id) is None:
            raise ValueError("LinguisticToken requires one ordered sentence ID.")
        if self.end <= self.start or self.end - self.start != len(self.text):
            raise ValueError("LinguisticToken range does not match its text.")
        if not self.lemma:
            raise ValueError("LinguisticToken lemma must be non-empty.")
        if not self.dependency_relation:
            raise ValueError("LinguisticToken dependency relation must be non-empty.")
        is_root = self.dependency_relation.casefold() == "root"
        if is_root != (self.head_token_id is None):
            raise ValueError("Only a root LinguisticToken omits its dependency head.")
        if self.head_token_id is not None and _LOCAL_TOKEN.fullmatch(self.head_token_id) is None:
            raise ValueError("LinguisticToken dependency head requires one local token ID.")


@dataclass(frozen=True)
class LinguisticAnalysis:
    """One complete Adapter result bound to source text and model identity."""

    source_text_sha256: str
    producer_id: str
    model_id: str
    model_version: str
    resource_identity: str
    tokens: tuple[LinguisticToken, ...]
    native_metadata_policy: str | None = None

    def __post_init__(self) -> None:
        if self.native_metadata_policy not in (None, NATIVE_TOKEN_METADATA_POLICY_ID) or (
            self.native_metadata_policy is None
            and any(t.xpos is not None or t.ud_features is not None for t in self.tokens)
        ):
            raise ValueError("Linguistic native metadata requires its explicit evidence policy.")
        if _SHA256.fullmatch(self.source_text_sha256) is None:
            raise ValueError("LinguisticAnalysis requires one source SHA-256 digest.")
        if any(not value for value in (self.producer_id, self.model_id, self.model_version)):
            raise ValueError("LinguisticAnalysis model identity must be complete.")
        if _SHA256.fullmatch(self.resource_identity) is None:
            raise ValueError("LinguisticAnalysis requires one Resource Installation identity.")
        expected_ids = tuple(f"t{ordinal}" for ordinal in range(1, len(self.tokens) + 1))
        if tuple(item.token_id for item in self.tokens) != expected_ids:
            raise ValueError("LinguisticToken IDs must be complete and ordered.")
        token_ids = frozenset(expected_ids)
        token_by_id = {item.token_id: item for item in self.tokens}
        expected_sentence_ids: list[str] = []
        previous_end = 0
        for token in self.tokens:
            if token.start < previous_end:
                raise ValueError("LinguisticToken ranges must be ordered and non-overlapping.")
            if token.sentence_id not in expected_sentence_ids:
                expected_sentence_ids.append(token.sentence_id)
            if token.head_token_id is not None and token.head_token_id not in token_ids:
                raise ValueError("LinguisticToken dependency head is unavailable.")
            if (
                token.head_token_id is not None
                and token_by_id[token.head_token_id].sentence_id != token.sentence_id
            ):
                raise ValueError("LinguisticToken dependency head crosses a sentence boundary.")
            previous_end = token.end
        if tuple(expected_sentence_ids) != tuple(
            f"s{ordinal}" for ordinal in range(1, len(expected_sentence_ids) + 1)
        ):
            raise ValueError("LinguisticToken sentence IDs must be complete and ordered.")
        for sentence_id in expected_sentence_ids:
            roots = [
                item
                for item in self.tokens
                if item.sentence_id == sentence_id and item.head_token_id is None
            ]
            if len(roots) != 1:
                raise ValueError("Each linguistic sentence requires exactly one dependency root.")


_LINGUISTIC_TOKENS_ADAPTER = TypeAdapter(tuple[LinguisticToken, ...])


class LinguisticAnalyzer(Protocol):
    """Port for fallible linguistic annotations over exact source text."""

    def analyze(self, request: LinguisticAnalysisInput) -> LinguisticAnalysis: ...


def linguistic_token_payload(token: LinguisticToken | None) -> dict[str, JsonValue]:
    if token is None:
        raise ValueError("A linguistic token payload requires one token.")
    return {
        "token_id": token.token_id,
        "sentence_id": token.sentence_id,
        "text": token.text,
        "start": token.start,
        "end": token.end,
        "lemma": token.lemma,
        "part_of_speech": token.part_of_speech.value,
        "dependency_relation": token.dependency_relation,
        "head_token_id": token.head_token_id,
        **({"xpos": token.xpos} if token.xpos is not None else {}),
        **({"ud_features": token.ud_features} if token.ud_features is not None else {}),
    }


def build_linguistic_analysis_trace(
    *,
    trace_run_id: str,
    source_segment_id: str,
    source_text: str,
    source_copy: SourceCopyView,
    analysis: LinguisticAnalysis,
    input_record_id: str,
    additional_input_record_ids: tuple[str, ...] = (),
    ordinal: int = 0,
    parent_trace_ids: tuple[str, ...] = (),
    include_authoritative_source: bool = False,
) -> ExtractionStageTrace:
    return build_extraction_stage_trace(
        trace_run_id=trace_run_id,
        ordinal=ordinal,
        stage_id="linguistic_analysis",
        stage_version=f"{analysis.model_id}:{analysis.model_version}"
        + (f":{analysis.native_metadata_policy}" if analysis.native_metadata_policy else ""),
        producer_id=analysis.producer_id,
        source_segment_id=source_segment_id,
        source_text_sha256=hashlib.sha256(source_text.encode()).hexdigest(),
        parent_trace_ids=parent_trace_ids,
        input_record_ids=tuple(sorted((input_record_id, *additional_input_record_ids))),
        configuration={
            "model_id": analysis.model_id,
            "model_version": analysis.model_version,
            "resource_identity": analysis.resource_identity,
            **(
                {"token_metadata_policy": analysis.native_metadata_policy}
                if analysis.native_metadata_policy
                else {}
            ),
        },
        input_payload={
            "source_copy_text": source_copy.text,
            **({"source_text": source_text} if include_authoritative_source else {}),
        },
        output_payload={
            "source_text_sha256": analysis.source_text_sha256,
            "tokens": [linguistic_token_payload(item) for item in analysis.tokens],
        },
        status=ExtractionStageStatus.COMPLETED,
    )


def decode_linguistic_analysis_trace(
    trace: ExtractionStageTrace, *, source_text: str
) -> tuple[LinguisticAnalysis, SourceCopyView]:
    """Read the exact raw specialist analysis before projecting to source ranges."""
    source_digest = hashlib.sha256(source_text.encode()).hexdigest()
    if (
        trace.stage_id != "linguistic_analysis"
        or trace.status is not ExtractionStageStatus.COMPLETED
        or trace.source_text_sha256 != source_digest
    ):
        raise ValueError("Event entity routing requires matching completed linguistic evidence.")
    source_copy = derive_source_copy_view(source_text)
    if trace.input.get("source_copy_text") != source_copy.text:
        raise ValueError("Event entity linguistic input does not match the derived Source copy.")
    if "source_text" in trace.input and trace.input["source_text"] != source_text:
        raise ValueError("Linguistic trace differs from its exact authoritative Source.")
    raw = trace.output.get("tokens")
    output_digest = hashlib.sha256(source_copy.text.encode()).hexdigest()
    if not isinstance(raw, list) or trace.output.get("source_text_sha256") != output_digest:
        raise ValueError("Event entity linguistic output does not match the derived Source copy.")
    tokens = _LINGUISTIC_TOKENS_ADAPTER.validate_json(json.dumps(raw), strict=True)
    if [linguistic_token_payload(token) for token in tokens] != raw or any(
        token.end > len(source_copy.text) or source_copy.text[token.start : token.end] != token.text
        for token in tokens
    ):
        raise ValueError("Event entity linguistic token does not match Source-copy characters.")
    configuration = trace.configuration
    model_id = configuration.get("model_id")
    version = configuration.get("model_version")
    resource = configuration.get("resource_identity")
    policy = configuration.get("token_metadata_policy")
    if (
        not isinstance(model_id, str)
        or not isinstance(version, str)
        or not isinstance(resource, str)
    ):
        raise ValueError("Event entity linguistic trace model identity is incomplete.")
    if (
        policy not in (None, NATIVE_TOKEN_METADATA_POLICY_ID)
        or (policy is None and trace.stage_version.endswith(":" + NATIVE_TOKEN_METADATA_POLICY_ID))
        or (
            policy is not None
            and trace.stage_version != f"{model_id}:{version}:{NATIVE_TOKEN_METADATA_POLICY_ID}"
        )
    ):
        raise ValueError(
            "Event entity linguistic native metadata policy differs from its retained trace."
        )
    return LinguisticAnalysis(
        source_text_sha256=output_digest,
        producer_id=trace.producer_id,
        model_id=model_id,
        model_version=version,
        resource_identity=resource,
        tokens=tokens,
        native_metadata_policy=NATIVE_TOKEN_METADATA_POLICY_ID if policy is not None else None,
    ), source_copy
