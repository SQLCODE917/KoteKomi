"""Source geometry for a held product classification, never an inferred assertion."""

from itertools import pairwise
from typing import Literal

from pydantic import BaseModel, ConfigDict

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import exact_named_occurrence, named_descriptor_heads
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    direct_dependents,
    source_exact_range,
)

IMPLICIT_PRODUCT_EVIDENCE_STAGE = "implicit_nominal_candidate_evidence"


class ImplicitProductEvidence(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    subject: SourceRange
    value: SourceRange
    support: SourceRange
    dependency_sentence: SourceRange
    focus_head_id: str
    appositive_head_id: str
    governing_head_id: str
    relation_hypothesis: Literal["classification"] = "classification"
    relation_source_span: None = None
    identity_id: None = None
    speaker: None = None
    reference_time: None = None
    polarity: None = None
    modality: None = None
    qualification_eligible: Literal[False] = False


def _contiguous(
    text: str,
    selected: tuple[EventEntityLinguisticToken, ...],
    sentence: tuple[EventEntityLinguisticToken, ...],
) -> SourceRange | None:
    if any(a.end > b.start or text[a.end : b.start].strip() for a, b in pairwise(selected)):
        return None
    return source_exact_range(text, selected, sentence)


def implicit_product_geometry(
    text: str, focus: SourceRange, tokens: tuple[EventEntityLinguisticToken, ...], offset: int
) -> ImplicitProductEvidence | None:
    """Use exact, segment-local syntax; returned ranges are paragraph-local."""
    binding = exact_named_occurrence(text, focus, tokens)
    if binding is None or len(binding[1]) != 1:
        return None
    head, _ = binding
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    roots = tuple(
        t for t in sentence if t.head_token_id is None and t.dependency_relation == "root"
    )
    dependents = direct_dependents(head, sentence)
    attachments = named_descriptor_heads(head, dependents, relation="appos")
    if (
        head.part_of_speech not in {"NOUN", "PROPN"}
        or head.dependency_relation == "conj"
        or len(roots) != 1
        or len(attachments) != 1
        or any(t.dependency_relation in {"conj", "cc"} for t in dependents)
    ):
        return None
    (appos,) = attachments
    if appos.part_of_speech != "NOUN" or appos.start < focus.end:
        return None
    branch = dependency_subtree(appos, children_by_head(sentence))
    competing = {"conj", "cc", "acl", "advcl", "ccomp", "xcomp", "parataxis", "appos"}
    if any(t != appos and t.dependency_relation.split(":")[0] in competing for t in branch):
        return None
    if (
        branch[0].dependency_relation == "punct"
        and branch[0].text == ","
        and branch[0].start == focus.end
        and branch[0].head_token_id == appos.token_id
    ):
        branch = branch[1:]
    full = _contiguous(text, sentence, sentence)
    value = _contiguous(text, branch, sentence)
    if (
        full is None
        or value is None
        or not (full.start <= focus.start < focus.end <= value.start < value.end <= full.end)
    ):
        return None

    def project(span: SourceRange) -> SourceRange:
        return SourceRange(start=offset + span.start, end=offset + span.end, text=span.text)

    return ImplicitProductEvidence(
        subject=project(focus),
        value=project(value),
        dependency_sentence=project(full),
        support=SourceRange(start=offset, end=offset + len(text), text=text),
        focus_head_id=head.token_id,
        appositive_head_id=appos.token_id,
        governing_head_id=roots[0].token_id,
    )
