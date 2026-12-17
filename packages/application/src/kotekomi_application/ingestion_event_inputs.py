"""Typed source bindings for Events retained by ingestion."""

from __future__ import annotations

from collections.abc import Mapping

from kotekomi_domain import DocumentRepresentationBundle
from pydantic import BaseModel, ConfigDict, Field

from kotekomi_application.context_planning import PARAGRAPH_SEGMENT_V2, paragraph_source_segments
from kotekomi_application.hybrid_event_semantics import HybridEventSemanticsPreview
from kotekomi_application.hybrid_event_triggers import HybridEventTriggerPreview
from kotekomi_application.hybrid_mention_interpretation import hybrid_source_segment_id
from kotekomi_application.source_ranges import SourceRange


class IngestionEventInput(BaseModel):
    """One retained Event joined to its paragraph-local trigger evidence."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    event_id: str = Field(pattern=r"^sge_[a-f0-9]{24}$")
    source_segment_id: str = Field(min_length=1)
    source_text_sha256: str = Field(pattern=r"^[a-f0-9]{64}$")
    text_view_id: str | None
    node_start_char: int = Field(ge=0)
    trigger: SourceRange
    trigger_head: SourceRange
    trigger_label: str = Field(min_length=1)

    @property
    def trigger_span(self) -> SourceRange:
        """Compatibility name for the paragraph-local Event expression."""
        return self.trigger

    @property
    def head_text(self) -> str:
        return self.trigger_head.text

    @property
    def expression_text(self) -> str:
        return self.trigger.text


def ingestion_event_inputs(
    *,
    source_text: str,
    representation_id: str,
    paragraph_node_id: str,
    node_start_char: int,
    stage_outputs: Mapping[str, object],
    bundle: DocumentRepresentationBundle | None = None,
) -> tuple[IngestionEventInput, ...]:
    """Join HP-6 Events to HP-4 triggers and paragraph coordinates once."""
    trigger_preview = stage_outputs.get("hp4_event_triggers")
    semantics_preview = stage_outputs.get("hp6_event_semantics")
    if trigger_preview is not None and not isinstance(trigger_preview, HybridEventTriggerPreview):
        raise ValueError("hp4_event_triggers output is not a HybridEventTriggerPreview.")
    if semantics_preview is not None and not isinstance(
        semantics_preview, HybridEventSemanticsPreview
    ):
        raise ValueError("hp6_event_semantics output is not a HybridEventSemanticsPreview.")
    if semantics_preview is None:
        return ()
    if trigger_preview is None:
        raise ValueError("Event semantics require their source trigger Preview.")
    for preview in (trigger_preview, semantics_preview):
        if (
            preview.representation_id != representation_id
            or preview.paragraph_node_id != paragraph_node_id
        ):
            raise ValueError("Event input Preview belongs to another paragraph.")
    if semantics_preview.parent_preview_id != trigger_preview.id:
        raise ValueError("Event semantics belong to another trigger Preview.")

    segments = {
        hybrid_source_segment_id(representation_id, paragraph_node_id, segment): segment
        for segment in paragraph_source_segments(source_text, PARAGRAPH_SEGMENT_V2)
    }
    text_view_id = None
    if bundle is not None:
        if bundle.representation.id != representation_id:
            raise ValueError("Event input source context belongs to another representation.")
        node = next((item for item in bundle.nodes if item.id == paragraph_node_id), None)
        if node is None or node.start_char != node_start_char:
            raise ValueError(
                "Event input paragraph coordinates disagree with their source context."
            )
        view = next((item for item in bundle.text_views if item.id == node.text_view_id), None)
        if view is None or not (
            node.start_char <= node.end_char <= len(view.text)
            and node.end_char - node.start_char == len(source_text)
            and view.text[node.start_char : node.end_char] == source_text
        ):
            raise ValueError("Event input paragraph coordinates fall outside their TextView.")
        text_view_id = node.text_view_id
    triggers = {trigger.id: trigger for trigger in trigger_preview.triggers}
    inputs: list[IngestionEventInput] = []
    for event in semantics_preview.source_grounded_events:
        trigger = triggers.get(event.trigger_id)
        if trigger is None:
            raise ValueError("Event references a missing source trigger.")
        if (
            event.source_segment_id != trigger.source_segment_id
            or event.source_text_sha256 != trigger.source_text_sha256
            or event.expression_text != trigger.text
            or event.head_text != trigger.head_text
        ):
            raise ValueError("Event and trigger source evidence disagree.")
        segment = segments.get(trigger.source_segment_id)
        if segment is None:
            raise ValueError("Event trigger references an unknown SourceSegment.")
        inputs.append(
            IngestionEventInput(
                event_id=event.id,
                source_segment_id=event.source_segment_id,
                source_text_sha256=event.source_text_sha256,
                text_view_id=text_view_id,
                node_start_char=node_start_char,
                trigger=_paragraph_range(
                    source_text=source_text,
                    segment_start=segment.start_char,
                    segment_text=segment.exact_text,
                    start=trigger.start,
                    end=trigger.end,
                    expected_text=trigger.text,
                ),
                trigger_head=_paragraph_range(
                    source_text=source_text,
                    segment_start=segment.start_char,
                    segment_text=segment.exact_text,
                    start=trigger.head_start,
                    end=trigger.head_end,
                    expected_text=trigger.head_text,
                ),
                trigger_label=trigger.event_type_label,
            )
        )
    return tuple(inputs)


def _paragraph_range(
    *,
    source_text: str,
    segment_start: int,
    segment_text: str,
    start: int,
    end: int,
    expected_text: str,
) -> SourceRange:
    if not 0 <= start < end <= len(segment_text) or segment_text[start:end] != expected_text:
        raise ValueError("Event trigger range disagrees with its SourceSegment.")
    paragraph_start = segment_start + start
    paragraph_end = segment_start + end
    if source_text[paragraph_start:paragraph_end] != expected_text:
        raise ValueError("Event trigger range disagrees with its paragraph.")
    return SourceRange(start=paragraph_start, end=paragraph_end, text=expected_text)
