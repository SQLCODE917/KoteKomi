"""Select one parser-owned sentence while preserving original Source coordinates."""

from dataclasses import dataclass
from itertools import groupby

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_reporting import quotations_are_sentence_local
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import trigger_head_token


@dataclass(frozen=True)
class SourceSentenceView:
    source: SourceRange
    tokens: tuple[EventEntityLinguisticToken, ...]
    trigger_span: tuple[int, int]

    def absolute_range(self, span: SourceRange) -> SourceRange:
        if not 0 <= span.start < span.end <= len(self.source.text) or (
            self.source.text[span.start : span.end] != span.text
        ):
            raise ValueError("Sentence-local argument differs from exact Source.")
        return SourceRange(
            start=self.source.start + span.start,
            end=self.source.start + span.end,
            text=span.text,
        )


def source_sentence_view(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
) -> SourceSentenceView | None:
    """Select a complete local sentence, never an invented Source segment or trace."""
    if not tokens:
        return None
    by_id = {t.token_id: t for t in tokens}
    if len(by_id) != len(tokens) or any(
        source_text[t.start : t.end] != t.text
        or (
            t.head_token_id is not None
            and (
                t.head_token_id not in by_id or by_id[t.head_token_id].sentence_id != t.sentence_id
            )
        )
        for t in tokens
    ):
        raise ValueError("Sentence view tokens differ from retained Source or dependencies.")
    if (
        source_text[: tokens[0].start].strip()
        or source_text[tokens[-1].end :].strip()
        or any(
            left.end > right.start or source_text[left.end : right.start].strip()
            for left, right in zip(tokens, tokens[1:], strict=False)
        )
    ):
        return None
    groups = tuple(tuple(group) for _, group in groupby(tokens, key=lambda t: t.sentence_id))
    if len(groups) != len({t.sentence_id for t in tokens}):
        return None
    windows = tuple(
        SourceRange(
            start=group[0].start,
            end=group[-1].end,
            text=source_text[group[0].start : group[-1].end],
        )
        for group in groups
    )
    if not quotations_are_sentence_local(source_text, tokens, windows):
        return None
    head = trigger_head_token(*trigger_span, tokens)
    if head is None:
        return None
    sentence, window = next(
        (group, span)
        for group, span in zip(groups, windows, strict=True)
        if group[0].sentence_id == head.sentence_id
    )
    # Existing role/constituent owners expect a complete local t1.. token stream.
    # This reversible map is internal only; original traces and segment IDs survive.
    ids = {t.token_id: f"t{i}" for i, t in enumerate(sentence, 1)}
    local = tuple(
        EventEntityLinguisticToken.model_validate(
            {
                **t.model_dump(mode="python"),
                "token_id": ids[t.token_id],
                "sentence_id": "s1",
                "head_token_id": ids[t.head_token_id] if t.head_token_id else None,
                "start": t.start - window.start,
                "end": t.end - window.start,
            }
        )
        for t in sentence
    )
    return SourceSentenceView(
        source=window,
        tokens=local,
        trigger_span=(trigger_span[0] - window.start, trigger_span[1] - window.start),
    )
