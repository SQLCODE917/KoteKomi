from pathlib import Path

import pytest
from kotekomi_adapters.wikidata_candidates import read_wikidata_snapshot

HEADER = "item,itemLabel,itemDescription,alias\n"


def test_snapshot_preserves_collisions_and_excludes_existing_ids(tmp_path: Path) -> None:
    path = tmp_path / "names.csv"
    path.write_text(
        HEADER + "http://www.wikidata.org/entity/Q42,Example A,first,ABC\n"
        "http://www.wikidata.org/entity/Q42,Example A,first,ABC\n"
        "http://www.wikidata.org/entity/Q41,Example B,second,ABC\n"
    )
    snapshot = read_wikidata_snapshot(path)
    assert [x.wikidata_id for x in snapshot.lookup("abc", ())] == ["Q41", "Q42"]
    assert [x.wikidata_id for x in snapshot.lookup("ABC", ("Q41",))] == ["Q42"]
    assert snapshot.lookup("EXAMPLE   A", ())[0].matched_name == "Example A"
    assert snapshot.lookup("AB", ()) == ()


@pytest.mark.parametrize(
    "row",
    [
        "bad-id,Example,example,",
        "http://www.wikidata.org/entity/Q42, ,example,",
        "http://www.wikidata.org/entity/Q42,Example",
    ],
)
def test_snapshot_rejects_broken_rows(tmp_path: Path, row: str) -> None:
    path = tmp_path / "names.csv"
    path.write_text(HEADER + row)
    with pytest.raises(ValueError, match="Wikidata row 2"):
        read_wikidata_snapshot(path)
