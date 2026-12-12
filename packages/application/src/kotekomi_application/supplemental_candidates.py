"""Unranked external identities for read-only review of exact occurrences."""

from __future__ import annotations

import unicodedata
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field


class SupplementalCandidate(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    wikidata_id: Annotated[str, Field(pattern=r"^Q[1-9][0-9]*$")]
    label: Annotated[str, Field(pattern=r"\S")]
    description: str
    matched_name: Annotated[str, Field(pattern=r"\S")]


def _key(text: str) -> str:
    return " ".join(unicodedata.normalize("NFC", text).casefold().split())


class CandidateSnapshot:
    """Index complete labels and aliases. Never assign a rank to an exact match."""

    def __init__(self, sha256: str, entries: list[SupplementalCandidate]) -> None:
        self.sha256 = sha256
        self._index: dict[str, dict[str, SupplementalCandidate]] = {}
        for entry in entries:
            by_id = self._index.setdefault(_key(entry.matched_name), {})
            by_id.setdefault(entry.wikidata_id, entry)

    def lookup(self, text: str, ranked_ids: tuple[str, ...]) -> tuple[SupplementalCandidate, ...]:
        matches = self._index.get(_key(text), {})
        return tuple(matches[qid] for qid in sorted(matches) if qid not in ranked_ids)
