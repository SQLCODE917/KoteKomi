"""Provider-independent pretokenized projections preserve original Source and trace tokens."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, cast

import pytest
from kotekomi_application.direct_source_event import derive_direct_source_event
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_token_windows import source_token_windows

_CASES = cast(
    list[dict[str, Any]],
    json.loads((Path(__file__).parent / "fixtures" / "source-token-windows.json").read_text()),
)


@pytest.mark.parametrize("case", _CASES, ids=[x["case"] for x in _CASES])
def test_provider_token_echo_and_range_projection_keep_exact_original_tokens(
    case: dict[str, Any],
) -> None:
    source = cast(str, case["source"])
    tokens = tuple(EventEntityLinguisticToken.model_validate(t) for t in case["tokens"])
    windows = source_token_windows(source, tokens)
    assert tuple(t for w in windows for t in w.tokens) == tokens
    for w in windows:
        aligned = w.bind_echo(w.token_texts)
        for start in range(len(w.tokens)):
            for end in range(start + 1, len(w.tokens) + 1):
                role = aligned.project_role("ARG1", start, end)
                selected = w.tokens[start:end]
                assert role.token_ids == tuple(t.token_id for t in selected)
                assert role.source_range.start == selected[0].start
                assert role.source_range.end == selected[-1].end
                assert role.source_range.text == source[selected[0].start : selected[-1].end]
        with pytest.raises(ValueError, match="echo"):
            w.bind_echo((*w.token_texts[:-1], "foreign"))
        for start, end in ((-1, 1), (0, len(w.tokens) + 1), (0, 0), (1, 0)):
            with pytest.raises(ValueError, match="interval"):
                aligned.project_role("ARG1", start, end)
    # Window geometry never promotes an Event that the original owner holds.
    if len(windows) > 1:
        head = next(t for t in tokens if t.dependency_relation == "root")
        assert (
            derive_direct_source_event(
                event_id="sge_scope_held",
                source_text=source,
                tokens=tokens,
                trigger_span=(head.start, head.end),
            )
            is None
        )


def test_corrupt_trace_geometry_cannot_open_provider_window() -> None:
    case = _CASES[0]
    source = cast(str, case["source"])
    tokens = tuple(EventEntityLinguisticToken.model_validate(t) for t in case["tokens"])
    first, *tail = tokens
    wrong_text = first.model_copy(update={"text": "X" * len(first.text)})
    foreign_head = first.model_copy(update={"head_token_id": tokens[-1].token_id})
    duplicate = tail[0].model_copy(update={"token_id": first.token_id})
    for invalid in (
        (wrong_text, *tail),
        (foreign_head, *tail),
        (first, duplicate, *tail[1:]),
        (first, *tail[1:]),
        tuple(reversed(tokens)),
    ):
        with pytest.raises(ValueError):
            source_token_windows(source, invalid)
