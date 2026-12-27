"""Exact speaker and quotation ranges for one quoted reporting Event."""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import children_by_head
from kotekomi_application.trigger_scope_split import (
    COMPLEMENT_RELATIONS,
    REPORTING_PREDICATE_LEMMAS,
)

_SUBJECT_RELATIONS = frozenset({"nsubj", "nsubj:pass"})
_NAME_RELATIONS = frozenset({"flat", "compound"})
_QUOTE_PAIRS = {
    "'": "'",
    '"': '"',
    "\u2018": "\u2019",
    "\u201c": "\u201d",
}
_CLOSING_QUOTES = frozenset(_QUOTE_PAIRS.values())
_QUOTATION_DELIMITERS = (
    frozenset(_QUOTE_PAIRS) | _CLOSING_QUOTES | frozenset("\u00ab\u00bb\u2039\u203a")
)


def has_quotation_delimiter(source_text: str) -> bool:
    """Detect possible quoted scope, including incomplete pairs."""
    return not _QUOTATION_DELIMITERS.isdisjoint(source_text)


def _paired_quotation(
    opening: EventEntityLinguisticToken,
    closing: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> bool:
    """Require one complete pair and leave competing same-delimiter quotes held."""
    return (
        _QUOTE_PAIRS.get(opening.text) == closing.text
        and opening.end < closing.start
        and not any(
            opening.end <= token.start
            and token.end <= closing.start
            and token.text in {opening.text, closing.text}
            for token in tokens
        )
    )


def source_owned_possessive_marker(
    marker: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> bool:
    """A parser-owned proper-name possessive marker is not a quotation delimiter."""
    if (marker.text, marker.part_of_speech, marker.dependency_relation) not in {
        ("'s", "PART", "case"),
        ("’s", "PART", "case"),
    }:
        return False
    head = next((t for t in tokens if t.token_id == marker.head_token_id), None)
    if head is None or (head.part_of_speech, head.dependency_relation) != ("PROPN", "nmod:poss"):
        return False
    return any(
        t.part_of_speech == "PROPN"
        and t.end == marker.start
        and t.sentence_id == head.sentence_id == marker.sentence_id
        and (
            t == head
            or (t.head_token_id == head.token_id and t.dependency_relation in {"flat", "compound"})
        )
        for t in tokens
    )


def has_unowned_quotation_delimiter(
    source_text: str, tokens: tuple[EventEntityLinguisticToken, ...]
) -> bool:
    """Keep all quotation holds except the exact grammatical possessive marker."""
    return bool(_quotation_positions(source_text, tokens, allow_owned_possessives=True))


def _quotation_positions(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    *,
    allow_owned_possessives: bool,
) -> tuple[int, ...]:
    owned: set[int] = (
        {
            t.start
            for t in tokens
            if source_text[t.start : t.end] == t.text and source_owned_possessive_marker(t, tokens)
        }
        if allow_owned_possessives
        else set()
    )
    return tuple(
        i for i, c in enumerate(source_text) if c in _QUOTATION_DELIMITERS and i not in owned
    )


def quotation_confined_to(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    context: SourceRange | None,
    *,
    allow_owned_possessives: bool = False,
) -> bool:
    """A single closed quotation may be content inside an already-owned context."""
    positions = _quotation_positions(
        source_text, tokens, allow_owned_possessives=allow_owned_possessives
    )
    return not positions or _closed_quotation_in_context(positions, tokens, context)


def _closed_quotation_in_context(
    positions: tuple[int, ...],
    tokens: tuple[EventEntityLinguisticToken, ...],
    context: SourceRange | None,
) -> bool:
    if context is None:
        return False
    delimiters = tuple(t for t in tokens if t.text in _QUOTATION_DELIMITERS)
    return (
        len(delimiters) == 2
        and all(context.start <= t.start < t.end <= context.end for t in delimiters)
        and _paired_quotation(delimiters[0], delimiters[1], tokens)
        and positions == tuple(t.start for t in delimiters)
    )


def quotation_confined_to_predicate_content(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    context: SourceRange,
    *,
    after: int,
    predicate_start: int,
) -> bool:
    """Prove the exact quote starts at the child predicate and closes its content."""
    positions = _quotation_positions(source_text, tokens, allow_owned_possessives=True)
    if not _closed_quotation_in_context(positions, tokens, context):
        return False
    opening, closing = positions
    return (
        after <= opening < predicate_start
        and not source_text[after:opening].strip()
        and not source_text[opening + 1 : predicate_start].strip()
        and closing + 1 == context.end
    )


def quotations_are_sentence_local(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    sentences: tuple[SourceRange, ...],
) -> bool:
    """Only independently closed local pairs may be separated from sibling context."""
    positions = _quotation_positions(source_text, tokens, allow_owned_possessives=True)
    delimiters = tuple(
        t for t in tokens if t.text in _QUOTATION_DELIMITERS and t.start in positions
    )
    if positions != tuple(t.start for t in delimiters):
        return False
    covered = 0
    for sentence in sentences:
        marks = tuple(t for t in delimiters if sentence.start <= t.start < t.end <= sentence.end)
        if not marks:
            continue
        if len(marks) != 2 or not _paired_quotation(marks[0], marks[1], tokens):
            return False
        covered += len(marks)
    return covered == len(delimiters)


class QuotedReportingArguments(BaseModel):
    """One reporting predicate's exact speaker and quoted content."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    speaker: SourceRange
    quotation: SourceRange
    carrier: SourceRange
    speaker_head_token_id: str
    quotation_head_token_id: str


class ContinuedQuotationAttribution(BaseModel):
    """One later quotation block linked to its preceding reporting carrier."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    speaker: SourceRange
    carrier: SourceRange
    continuation: SourceRange


def closed_characterization_before(
    source_text: str,
    complement: EventEntityLinguisticToken,
    coordinator: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> bool:
    """Prove one complete quoted complement owned by the preceding characterization."""
    ids = _subtree_token_ids(complement, children_by_head(tokens))
    branch = tuple(sorted((t for t in tokens if t.token_id in ids), key=lambda t: t.start))
    if len(branch) < 3:
        return False
    opening, closing = branch[0], branch[-1]
    delimiters = tuple(t for t in tokens if t.text in _QUOTATION_DELIMITERS)
    return (
        _paired_quotation(opening, closing, branch)
        and delimiters == (opening, closing)
        and not source_text[closing.end : coordinator.start].strip()
        and all(t.token_id in ids for t in tokens if opening.start <= t.start < closing.end)
        and all(t.text == source_text[t.start : t.end] for t in branch)
    )


def has_unrepresented_governed_quotation(
    *,
    source_text: str,
    reporting_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    represented_object: SourceRange | None,
) -> bool:
    """Find direct quoted complements that the exact object does not cover."""
    lemma = reporting_head.lemma.casefold()
    if lemma not in REPORTING_PREDICATE_LEMMAS and lemma != "call":
        return False
    children = children_by_head(tokens)
    dependents = tuple(
        token
        for token in children.get(reporting_head.token_id, ())
        if token.sentence_id == reporting_head.sentence_id
    )
    by_id = {token.token_id: token for token in tokens}
    for complement in dependents:
        if complement.dependency_relation not in COMPLEMENT_RELATIONS:
            continue
        branch = tuple(by_id[token_id] for token_id in _subtree_token_ids(complement, children))
        first = min(branch, key=lambda token: token.start)
        last = max(branch, key=lambda token: token.end)
        opening = tuple(
            token
            for token in dependents
            if token.text in _QUOTE_PAIRS
            and token.end <= first.start
            and not source_text[token.end : first.start].strip()
        )
        closing = tuple(
            token
            for token in dependents
            if token.text in _CLOSING_QUOTES
            and last.end <= token.start
            and not source_text[last.end : token.start].strip()
        )
        if first.text in _QUOTE_PAIRS:
            opening = (*opening, first)
        if last.text in _CLOSING_QUOTES:
            closing = (last, *closing)
        if not opening and not closing:
            continue
        if (
            len(opening) != 1
            or len(closing) != 1
            or not _paired_quotation(opening[0], closing[0], branch)
        ):
            return True
        if represented_object is None or not (
            represented_object.start <= opening[0].start
            and closing[0].end <= represented_object.end
        ):
            return True
    return False


def quoted_reporting_arguments(
    *,
    source_text: str,
    reporting_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> QuotedReportingArguments | None:
    """Return exact arguments for one dependency-backed direct quotation.

    The narrow route requires one reporting predicate, one grammatical subject,
    one ``ccomp`` content head, and matching quotation marks around that content.
    Appositive material beside the subject remains outside the speaker name.
    """
    if reporting_head.lemma.casefold() not in REPORTING_PREDICATE_LEMMAS:
        return None
    by_id = {token.token_id: token for token in tokens}
    if by_id.get(reporting_head.token_id) != reporting_head:
        raise ValueError("Quoted reporting head is absent from the linguistic evidence.")
    _validate_tokens(source_text, tokens)

    children = children_by_head(tokens)
    dependents = children.get(reporting_head.token_id, ())
    speakers = tuple(
        token
        for token in dependents
        if token.dependency_relation in _SUBJECT_RELATIONS
        and token.sentence_id == reporting_head.sentence_id
    )
    quotations = tuple(
        token
        for token in dependents
        if token.dependency_relation == "ccomp" and token.sentence_id == reporting_head.sentence_id
    )
    if len(speakers) != 1 or len(quotations) != 1:
        return None

    speaker_head = speakers[0]
    speaker_ids = _name_token_ids(speaker_head, children)
    speaker = _range(source_text, speaker_ids, by_id)

    quotation_head = quotations[0]
    quotation_ids = _subtree_token_ids(quotation_head, children)
    quotation_tokens = tuple(
        sorted((by_id[token_id] for token_id in quotation_ids), key=lambda token: token.start)
    )
    if len(quotation_tokens) < 3 or not _paired_quotation(
        quotation_tokens[0], quotation_tokens[-1], quotation_tokens
    ):
        return None
    quotation = _range(source_text, quotation_ids, by_id)
    if speaker.start < quotation.end and quotation.start < speaker.end:
        return None
    carrier_ids = _subtree_token_ids(reporting_head, children) - quotation_ids
    carrier = _range(source_text, carrier_ids, by_id)
    return QuotedReportingArguments(
        speaker=speaker,
        quotation=quotation,
        carrier=carrier,
        speaker_head_token_id=speaker_head.token_id,
        quotation_head_token_id=quotation_head.token_id,
    )


def continued_quotation_attribution(
    *,
    source_text: str,
    event_head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> ContinuedQuotationAttribution | None:
    """Link an Event inside an adjacent later quotation to one prior speaker.

    The prior sentence must satisfy the direct-quotation contract.
    Its reporting carrier must be followed immediately by a new quoted block.
    The Event head must occur inside that block.
    """
    by_id = {token.token_id: token for token in tokens}
    if by_id.get(event_head.token_id) != event_head:
        raise ValueError("Continued quotation head is absent from the linguistic evidence.")
    _validate_tokens(source_text, tokens)
    candidates: list[ContinuedQuotationAttribution] = []
    for token in tokens:
        if (
            token.start >= event_head.start
            or token.lemma.casefold() not in REPORTING_PREDICATE_LEMMAS
        ):
            continue
        reported = quoted_reporting_arguments(
            source_text=source_text,
            reporting_head=token,
            tokens=tokens,
        )
        if reported is None or reported.carrier.end > event_head.start:
            continue
        continuation = adjacent_quotation(
            source_text=source_text,
            after=reported.carrier.end,
            containing_start=event_head.start,
            containing_end=event_head.end,
        )
        if continuation is None:
            continue
        candidates.append(
            ContinuedQuotationAttribution(
                speaker=reported.speaker,
                carrier=reported.carrier,
                continuation=continuation,
            )
        )
    if len(candidates) != 1:
        return None
    return candidates[0]


def adjacent_quotation(
    *, source_text: str, after: int, containing_start: int, containing_end: int
) -> SourceRange | None:
    cursor = after
    while cursor < len(source_text) and source_text[cursor].isspace():
        cursor += 1
    if cursor >= len(source_text):
        return None
    opening = source_text[cursor]
    closing = _QUOTE_PAIRS.get(opening)
    if closing is None:
        return None
    end = source_text.find(closing, cursor + 1)
    # Apostrophes inside words do not close the adjacent quotation.
    while (
        closing in {"'", "\u2019"}
        and cursor < end < len(source_text) - 1
        and source_text[end - 1].isalnum()
        and source_text[end + 1].isalnum()
    ):
        end = source_text.find(closing, end + 1)
    if end < 0 or not cursor < containing_start < containing_end <= end:
        return None
    return SourceRange(start=cursor, end=end + 1, text=source_text[cursor : end + 1])


def _validate_tokens(source_text: str, tokens: tuple[EventEntityLinguisticToken, ...]) -> None:
    for token in tokens:
        if (
            not 0 <= token.start < token.end <= len(source_text)
            or source_text[token.start : token.end] != token.text
        ):
            raise ValueError("Quoted reporting token disagrees with the source text.")


def _name_token_ids(
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> frozenset[str]:
    included = {head.token_id}
    pending = [head]
    while pending:
        parent = pending.pop()
        for child in children.get(parent.token_id, ()):
            if (
                child.token_id in included
                or child.sentence_id != head.sentence_id
                or child.dependency_relation not in _NAME_RELATIONS
                or child.part_of_speech != "PROPN"
            ):
                continue
            included.add(child.token_id)
            pending.append(child)
    return frozenset(included)


def _subtree_token_ids(
    root: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> frozenset[str]:
    included: set[str] = set()
    pending = [root]
    while pending:
        token = pending.pop()
        if token.token_id in included or token.sentence_id != root.sentence_id:
            continue
        included.add(token.token_id)
        pending.extend(children.get(token.token_id, ()))
    return frozenset(included)


def _range(
    source_text: str,
    token_ids: frozenset[str],
    by_id: dict[str, EventEntityLinguisticToken],
) -> SourceRange:
    ordered = sorted((by_id[token_id] for token_id in token_ids), key=lambda token: token.start)
    start = ordered[0].start
    end = ordered[-1].end
    return SourceRange(start=start, end=end, text=source_text[start:end])
