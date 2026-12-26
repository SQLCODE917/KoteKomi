"""Source-disjoint scope controls from pinned CPU Stanza evidence.

Frozen dependency geometry prevents a scripted root from proving a construction
that the actual parser does not produce. No models or mocks run in CI.
"""

import pytest
from kotekomi_application.decontextualization_composition import has_source_subject_report_scope
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange

# Pinned resource identity: 9ed4ef7688d02d2e5001feef1e7c7bcabae1e333e73ca1a1a91a52480302d6ae
# Columns: text, lemma, POS, dependency, head token number. Source offsets are exact.
_CASES = [
    (
        "independent",
        "The gallery is open at Oak Library, but organizers called the opening "
        "“a milestone” and visitors praised the display.",
        True,
        "t20",
        "t19",
        [
            ("The", "the", "DET", "det", 2),
            ("gallery", "gallery", "NOUN", "nsubj", 4),
            ("is", "be", "AUX", "cop", 4),
            ("open", "open", "ADJ", "root", 0),
            ("at", "at", "ADP", "case", 7),
            ("Oak", "Oak", "PROPN", "compound", 7),
            ("Library", "Library", "PROPN", "obl", 4),
            (",", ",", "PUNCT", "punct", 11),
            ("but", "but", "CCONJ", "cc", 11),
            ("organizers", "organizer", "NOUN", "nsubj", 11),
            ("called", "call", "VERB", "conj", 4),
            ("the", "the", "DET", "det", 13),
            ("opening", "opening", "NOUN", "obj", 11),
            ("“", '"', "PUNCT", "punct", 16),
            ("a", "a", "DET", "det", 16),
            ("milestone", "milestone", "NOUN", "xcomp", 11),
            ("”", '"', "PUNCT", "punct", 16),
            ("and", "and", "CCONJ", "cc", 20),
            ("visitors", "visitor", "NOUN", "nsubj", 20),
            ("praised", "praise", "VERB", "conj", 11),
            ("the", "the", "DET", "det", 22),
            ("display", "display", "NOUN", "obj", 20),
            (".", ".", "PUNCT", "punct", 4),
        ],
    ),
    (
        "modal_carrier",
        "The gallery might be open at Oak Library, but organizers called the opening "
        "“a milestone” and visitors praised the display.",
        False,
        "t21",
        "t20",
        [
            ("The", "the", "DET", "det", 2),
            ("gallery", "gallery", "NOUN", "nsubj", 5),
            ("might", "might", "AUX", "aux", 5),
            ("be", "be", "AUX", "cop", 5),
            ("open", "open", "ADJ", "root", 0),
            ("at", "at", "ADP", "case", 8),
            ("Oak", "Oak", "PROPN", "compound", 8),
            ("Library", "Library", "PROPN", "obl", 5),
            (",", ",", "PUNCT", "punct", 12),
            ("but", "but", "CCONJ", "cc", 12),
            ("organizers", "organizer", "NOUN", "nsubj", 12),
            ("called", "call", "VERB", "conj", 5),
            ("the", "the", "DET", "det", 14),
            ("opening", "opening", "NOUN", "obj", 12),
            ("“", '"', "PUNCT", "punct", 17),
            ("a", "a", "DET", "det", 17),
            ("milestone", "milestone", "NOUN", "xcomp", 12),
            ("”", '"', "PUNCT", "punct", 17),
            ("and", "and", "CCONJ", "cc", 21),
            ("visitors", "visitor", "NOUN", "nsubj", 21),
            ("praised", "praise", "VERB", "conj", 12),
            ("the", "the", "DET", "det", 23),
            ("display", "display", "NOUN", "obj", 21),
            (".", ".", "PUNCT", "punct", 5),
        ],
    ),
    (
        "attributed",
        "Officials said the gallery was open at Oak Library and visitors praised the display.",
        False,
        "t12",
        "t11",
        [
            ("Officials", "official", "NOUN", "nsubj", 2),
            ("said", "say", "VERB", "root", 0),
            ("the", "the", "DET", "det", 4),
            ("gallery", "gallery", "NOUN", "nsubj", 6),
            ("was", "be", "AUX", "cop", 6),
            ("open", "open", "ADJ", "ccomp", 2),
            ("at", "at", "ADP", "case", 9),
            ("Oak", "Oak", "PROPN", "compound", 9),
            ("Library", "Library", "PROPN", "obl", 6),
            ("and", "and", "CCONJ", "cc", 12),
            ("visitors", "visitor", "NOUN", "nsubj", 12),
            ("praised", "praise", "VERB", "conj", 2),
            ("the", "the", "DET", "det", 14),
            ("display", "display", "NOUN", "obj", 12),
            (".", ".", "PUNCT", "punct", 2),
        ],
    ),
    (
        "unclosed_quote",
        "The gallery is open at Oak Library, but organizers called the opening "
        "“a milestone and visitors praised the display.",
        False,
        "t19",
        "t18",
        [
            ("The", "the", "DET", "det", 2),
            ("gallery", "gallery", "NOUN", "nsubj", 4),
            ("is", "be", "AUX", "cop", 4),
            ("open", "open", "ADJ", "root", 0),
            ("at", "at", "ADP", "case", 7),
            ("Oak", "Oak", "PROPN", "compound", 7),
            ("Library", "Library", "PROPN", "obl", 4),
            (",", ",", "PUNCT", "punct", 11),
            ("but", "but", "CCONJ", "cc", 11),
            ("organizers", "organizer", "NOUN", "nsubj", 11),
            ("called", "call", "VERB", "conj", 4),
            ("the", "the", "DET", "det", 13),
            ("opening", "opening", "NOUN", "obj", 11),
            ("“", '"', "PUNCT", "punct", 16),
            ("a", "a", "DET", "det", 16),
            ("milestone", "milestone", "NOUN", "appos", 13),
            ("and", "and", "CCONJ", "cc", 19),
            ("visitors", "visitor", "NOUN", "nsubj", 19),
            ("praised", "praise", "VERB", "conj", 11),
            ("the", "the", "DET", "det", 21),
            ("display", "display", "NOUN", "obj", 19),
            (".", ".", "PUNCT", "punct", 4),
        ],
    ),
    (
        "direct",
        "Volunteers praised the display.",
        True,
        "t2",
        "t1",
        [
            ("Volunteers", "volunteer", "NOUN", "nsubj", 2),
            ("praised", "praise", "VERB", "root", 0),
            ("the", "the", "DET", "det", 4),
            ("display", "display", "NOUN", "obj", 2),
            (".", ".", "PUNCT", "punct", 2),
        ],
    ),
    (
        "modal",
        "Volunteers may praise the display.",
        False,
        "t3",
        "t1",
        [
            ("Volunteers", "volunteer", "NOUN", "nsubj", 3),
            ("may", "may", "AUX", "aux", 3),
            ("praise", "praise", "VERB", "root", 0),
            ("the", "the", "DET", "det", 5),
            ("display", "display", "NOUN", "obj", 3),
            (".", ".", "PUNCT", "punct", 3),
        ],
    ),
    (
        "negated",
        "Volunteers did not praise the display.",
        False,
        "t4",
        "t1",
        [
            ("Volunteers", "volunteer", "NOUN", "nsubj", 4),
            ("did", "do", "AUX", "aux", 4),
            ("not", "not", "PART", "advmod", 4),
            ("praise", "praise", "VERB", "root", 0),
            ("the", "the", "DET", "det", 6),
            ("display", "display", "NOUN", "obj", 4),
            (".", ".", "PUNCT", "punct", 4),
        ],
    ),
    (
        "question",
        "Volunteers praised the display?",
        False,
        "t2",
        "t1",
        [
            ("Volunteers", "volunteer", "NOUN", "nsubj", 2),
            ("praised", "praise", "VERB", "root", 0),
            ("the", "the", "DET", "det", 4),
            ("display", "display", "NOUN", "obj", 2),
            ("?", "?", "PUNCT", "punct", 2),
        ],
    ),
]


@pytest.mark.parametrize(
    ("name", "source", "expected", "head_id", "subject_id", "rows"),
    _CASES,
    ids=[case[0] for case in _CASES],
)
def test_source_subject_scope(
    name: str,
    source: str,
    expected: bool,
    head_id: str,
    subject_id: str,
    rows: list[tuple[str, str, str, str, int]],
) -> None:
    tokens: list[EventEntityLinguisticToken] = []
    end = 0
    for i, (word, lemma, pos, dep, parent) in enumerate(rows, 1):
        start = source.index(word, end)
        end = start + len(word)
        tokens.append(
            EventEntityLinguisticToken(
                token_id=f"t{i}",
                sentence_id="s1",
                text=word,
                start=start,
                end=end,
                lemma=lemma,
                part_of_speech=pos,
                dependency_relation=dep,
                head_token_id=f"t{parent}" if parent else None,
            )
        )
    by_id = {token.token_id: token for token in tokens}
    start = source.index("the display")
    assert (
        has_source_subject_report_scope(
            source,
            by_id[head_id],
            by_id[subject_id],
            SourceRange(start=start, end=start + len("the display"), text="the display"),
            tuple(tokens),
        )
        is expected
    ), name
