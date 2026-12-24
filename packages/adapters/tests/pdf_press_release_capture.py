"""Exact snapshots of the same press-release PDF under the two tested Docling pins."""

from dataclasses import dataclass


@dataclass(frozen=True)
class PressReleaseCapture:
    iowa_paragraph_sha256: str
    iowa_right: float
    priority_sentence: str
    priority_right: float
    metrics: dict[str, int]


_CAPTURES = {
    "2.111.0": PressReleaseCapture(
        iowa_paragraph_sha256="648526fa7f357321d5a8e67df768dcb6c970aefdd64cb2c78900f81b1ffd6347",
        iowa_right=538.12912,
        priority_sentence=(
            "The CHIP highlights four key health priorities"
            "healthcare access, mental health, housing, "
            "and food security -identified through community input and data collection in the "
            "community health assessment."
        ),
        priority_right=539.12056,
        metrics={
            "logical_text_char_count": 2328,
            "display_text_char_count": 2481,
            "reading_order_node_count": 17,
            "heading_node_count": 2,
            "paragraph_node_count": 15,
            "embedded_node_count": 19,
            "source_region_count": 19,
        },
    ),
    "2.153.0": PressReleaseCapture(
        iowa_paragraph_sha256="c40efeef6bd2068a1bdc3f2600a1226e26fb65d134a4f08c08b6d72f12676b33",
        iowa_right=534.94224,
        priority_sentence=(
            "The CHIP highlights four key health priorities\u2014"
            "healthcare access, mental health, housing, and food security\u2014"
            "identified through community input and data collection in the "
            "community health assessment."
        ),
        priority_right=536.17288,
        metrics={
            "logical_text_char_count": 2325,
            "display_text_char_count": 2478,
            "reading_order_node_count": 15,
            "heading_node_count": 3,
            "paragraph_node_count": 12,
            "embedded_node_count": 17,
            "source_region_count": 17,
        },
    ),
}


def press_release_capture(parser_version: str) -> PressReleaseCapture:
    return _CAPTURES[parser_version]
