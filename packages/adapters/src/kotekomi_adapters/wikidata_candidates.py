"""Load a bounded local Wikidata Query Service CSV export for Event review."""

from __future__ import annotations

import csv
import hashlib
import io
import re
from pathlib import Path

from kotekomi_application.supplemental_candidates import CandidateSnapshot, SupplementalCandidate

_MAX_BYTES = 8 * 1024 * 1024
_ENTITY = re.compile(r"https?://www\.wikidata\.org/entity/(Q[1-9][0-9]*)")


def read_wikidata_snapshot(path: Path) -> CandidateSnapshot:
    """Bind the digest to the bytes parsed, including aliases and descriptions."""
    with path.open("rb") as stream:
        data = stream.read(_MAX_BYTES + 1)
    if len(data) > _MAX_BYTES:
        raise ValueError("Wikidata CSV exceeds 8 MiB.")
    rows = csv.reader(io.StringIO(data.decode("utf-8-sig"), newline=""), strict=True)
    entries: list[SupplementalCandidate] = []
    seen: dict[str, tuple[str, str]] = {}
    try:
        if next(rows, None) != ["item", "itemLabel", "itemDescription", "alias"]:
            raise ValueError("Expected Wikidata CSV columns item,itemLabel,itemDescription,alias.")
        for row in rows:
            if len(row) != 4 or not (match := _ENTITY.fullmatch(row[0])) or not row[1].strip():
                raise ValueError(f"Invalid Wikidata row {rows.line_num}.")
            _, label, description, alias = row
            qid = match[1]
            if qid not in seen:
                seen[qid] = (label, description)
                entries.append(
                    SupplementalCandidate(
                        wikidata_id=qid, label=label, description=description, matched_name=label
                    )
                )
            elif seen[qid] != (label, description):
                raise ValueError(f"Inconsistent Wikidata row {rows.line_num} for {qid}.")
            if alias:
                entries.append(
                    SupplementalCandidate(
                        wikidata_id=qid, label=label, description=description, matched_name=alias
                    )
                )
    except csv.Error as error:
        raise ValueError(f"Malformed Wikidata CSV at line {rows.line_num}.") from error
    return CandidateSnapshot(hashlib.sha256(data).hexdigest(), entries)
