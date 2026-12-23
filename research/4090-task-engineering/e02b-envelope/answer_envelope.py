"""Recognize a single Markdown JSON envelope without interpreting its payload."""
import re

JSON_WHITESPACE = " \t\r\n"
FENCE_START = "```"
FENCED_JSON = re.compile(r"\A" + FENCE_START + r"json\r?\n(.*?)\r?\n" + FENCE_START + r"\Z", re.DOTALL)
INNER_FENCE = re.compile(r"(?m)^[ \t]*" + FENCE_START)


class EnvelopeError(ValueError):
    """The response claimed a fence but did not use the complete single-block shape."""


def unwrap_answer(text: str) -> str:
    """Return unwrapped payload bytes-as-text or the original raw answer."""
    trimmed = text.strip(JSON_WHITESPACE)
    if not trimmed.startswith(FENCE_START):
        return text
    match = FENCED_JSON.fullmatch(trimmed)
    if match is None or INNER_FENCE.search(match[1]):
        raise EnvelopeError("invalid JSON fence")
    return match[1]
