from __future__ import annotations

import hashlib
from dataclasses import dataclass
from pathlib import Path

import pytest
from kotekomi_adapters.qanom_nominalization import QANomNominalizationAnalyzer
from kotekomi_adapters.stanza_linguistic_analysis import StanzaLinguisticAnalyzer
from kotekomi_application import (
    LinguisticAnalysis,
    LinguisticAnalysisInput,
    LinguisticToken,
    NominalizationAnalysisInput,
    UniversalPartOfSpeech,
)


@dataclass
class _Word:
    id: int
    text: str
    start_char: int | None
    end_char: int | None
    lemma: str | None
    upos: str | None
    deprel: str | None
    head: int
    xpos: str | None = None
    feats: str | None = None


@dataclass
class _Sentence:
    words: tuple[_Word, ...]


@dataclass
class _Document:
    sentences: tuple[_Sentence, ...]


class _Pipeline:
    def __init__(self, document: _Document) -> None:
        self.document = document

    def __call__(self, text: str) -> _Document:
        assert text == "Anthropic–DoD partnered."
        return self.document


def _document(*, changed: bool = False, upos: str = "PROPN") -> _Document:
    return _Document(
        (
            _Sentence(
                (
                    _Word(
                        1,
                        "Changed" if changed else "Anthropic",
                        0,
                        9,
                        "Anthropic",
                        upos,
                        "nsubj",
                        4,
                    ),
                    _Word(2, "–", 9, 10, "–", "PUNCT", "punct", 4),
                    _Word(3, "DoD", 10, 13, "DoD", "PROPN", "appos", 1),
                    _Word(
                        4,
                        "partnered",
                        14,
                        23,
                        "partner",
                        "VERB",
                        "root",
                        0,
                        "VBD",
                        "Mood=Ind|Tense=Past|VerbForm=Fin",
                    ),
                    _Word(5, ".", 23, 24, ".", "PUNCT", "punct", 4),
                )
            ),
        )
    )


def test_stanza_adapter_preserves_exact_unicode_offsets_and_dependencies(
    tmp_path: Path,
) -> None:
    result = StanzaLinguisticAnalyzer(
        model_directory=tmp_path,
        resource_identity="a" * 64,
        pipeline=_Pipeline(_document()),
    ).analyze(LinguisticAnalysisInput("Anthropic–DoD partnered."))

    assert (
        result.source_text_sha256 == hashlib.sha256("Anthropic–DoD partnered.".encode()).hexdigest()
    )
    assert result.model_id == "en_ewt"
    assert result.resource_identity == "a" * 64
    assert [(item.token_id, item.sentence_id, item.text) for item in result.tokens] == [
        ("t1", "s1", "Anthropic"),
        ("t2", "s1", "–"),
        ("t3", "s1", "DoD"),
        ("t4", "s1", "partnered"),
        ("t5", "s1", "."),
    ]
    assert result.tokens[3].head_token_id is None
    assert result.tokens[0].head_token_id == "t4"
    assert result.tokens[3].xpos == "VBD"
    assert result.tokens[3].ud_features == "Mood=Ind|Tense=Past|VerbForm=Fin"
    assert result.tokens[0].xpos is None and result.tokens[0].ud_features is None
    assert result.native_metadata_policy == "linguistic_native_metadata_v1"
    from kotekomi_application.context_planning import derive_source_copy_view
    from kotekomi_application.event_entity_connections import (
        event_entity_linguistic_evidence_from_trace,
    )
    from kotekomi_application.hybrid_event_trigger_preview import (
        _linguistic_analysis_trace,  # pyright: ignore[reportPrivateUsage]
    )

    source = "Anthropic–DoD partnered."
    trace = _linguistic_analysis_trace(
        trace_run_id="fixture-native-token-metadata",
        source_segment_id="fixture-segment",
        source_text=source,
        source_copy=derive_source_copy_view(source),
        analysis=result,
        input_record_id="fixture-parent",
    )
    mapped = event_entity_linguistic_evidence_from_trace(trace, source_text=source)
    assert trace.configuration["token_metadata_policy"] == result.native_metadata_policy
    assert trace.stage_version.endswith(":" + result.native_metadata_policy)
    assert mapped.native_metadata_policy == result.native_metadata_policy
    assert (
        mapped.tokens[3].xpos == "VBD"
        and mapped.tokens[3].ud_features == result.tokens[3].ud_features
    )
    assert "xpos" not in mapped.tokens[0].model_dump(mode="json")
    assert "ud_features" not in mapped.tokens[0].model_dump(mode="json")
    for modification in (
        {"stage_version": "en_ewt:1.14.0"},
        {
            "configuration": {
                k: v for k, v in trace.configuration.items() if k != "token_metadata_policy"
            }
        },
    ):
        with pytest.raises(ValueError, match="linguistic native metadata"):
            event_entity_linguistic_evidence_from_trace(
                trace.model_copy(update=modification), source_text=source
            )


@pytest.mark.parametrize(
    ("document", "message"),
    [
        (_document(changed=True), "exact source characters"),
        (_document(upos="UNKNOWN"), "unsupported part of speech"),
    ],
)
def test_stanza_adapter_rejects_invalid_boundary_output(
    tmp_path: Path,
    document: _Document,
    message: str,
) -> None:
    analyzer = StanzaLinguisticAnalyzer(
        model_directory=tmp_path,
        resource_identity="a" * 64,
        pipeline=_Pipeline(document),
    )

    with pytest.raises(ValueError, match=message):
        analyzer.analyze(LinguisticAnalysisInput("Anthropic–DoD partnered."))


def test_qanom_adapter_scores_only_source_bound_common_nouns(tmp_path: Path) -> None:
    source = "They reached an agreement."
    analysis = LinguisticAnalysis(
        source_text_sha256=hashlib.sha256(source.encode()).hexdigest(),
        producer_id="fixture",
        model_id="fixture",
        model_version="1",
        resource_identity="a" * 64,
        tokens=(
            LinguisticToken(
                "t1", "s1", "They", 0, 4, "they", UniversalPartOfSpeech.PRONOUN, "nsubj", "t2"
            ),
            LinguisticToken(
                "t2", "s1", "reached", 5, 12, "reach", UniversalPartOfSpeech.VERB, "root", None
            ),
            LinguisticToken(
                "t3", "s1", "an", 13, 15, "a", UniversalPartOfSpeech.DETERMINER, "det", "t4"
            ),
            LinguisticToken(
                "t4",
                "s1",
                "agreement",
                16,
                25,
                "agreement",
                UniversalPartOfSpeech.NOUN,
                "obj",
                "t2",
            ),
            LinguisticToken(
                "t5", "s1", ".", 25, 26, ".", UniversalPartOfSpeech.PUNCTUATION, "punct", "t2"
            ),
        ),
    )
    lexical = tmp_path / "lexical"
    lexical.mkdir()
    (lexical / "catvar21.signed").write_text("agreement_N%fixture", encoding="utf-8")
    (lexical / "nom_verb_pairs.txt").write_text("", encoding="utf-8")
    analyzer = QANomNominalizationAnalyzer(
        model_directory=(tmp_path / "model").resolve(),
        lexical_resource_directory=lexical.resolve(),
        resource_identity="b" * 64,
        scorer=lambda _text, nouns: tuple((2.0, -2.0) for _ in nouns),
    )

    result = analyzer.analyze(NominalizationAnalysisInput(source, analysis))

    assert len(result.candidates) == 1
    candidate = result.candidates[0]
    assert candidate.text == "agreement"
    assert candidate.lexical_candidate is True
    assert candidate.nominalization_probability > result.threshold
