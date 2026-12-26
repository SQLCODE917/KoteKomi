"""Exact appositive adjunct roles that can disambiguate a selector overrun."""

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_reporting import has_quotation_delimiter
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    source_exact_range,
)


def appositive_relation_range(
    source: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    subject: SourceRange,
    selected: SourceRange,
    object_: SourceRange,
) -> SourceRange | None:
    """Bind one detached relation when the selected end runs into its exact object."""
    if not (subject.end <= selected.start < object_.start < selected.end <= object_.end):
        return None
    if "?" in source or has_quotation_delimiter(source):
        return None
    if len({t.sentence_id for t in tokens}) != 1:
        return None
    by_id = {t.token_id: t for t in tokens}
    branches = children_by_head(tokens)
    predicate = next((t for t in tokens if t.start == selected.start), None)
    if predicate is None or (predicate.part_of_speech, predicate.dependency_relation) != (
        "VERB",
        "acl",
    ):
        return None
    nominal = by_id.get(predicate.head_token_id or "")
    if nominal is None or (nominal.part_of_speech, nominal.dependency_relation) != (
        "NOUN",
        "appos",
    ):
        return None
    head = by_id.get(nominal.head_token_id or "")
    if head is None or (head.part_of_speech, head.dependency_relation) != ("PROPN", "obj"):
        return None
    root = by_id.get(head.head_token_id or "")
    if root is None or (root.part_of_speech, root.dependency_relation) != ("VERB", "root"):
        return None
    if not (root.end <= subject.start < nominal.start < predicate.start):
        return None
    if source[subject.end : nominal.start].lstrip()[:1] != ",":
        return None
    if source[object_.end :].lstrip()[:1] != ",":
        return None

    root_roles = branches.get(root.token_id, ())
    continuation = tuple(t for t in root_roles if t.dependency_relation in {"advcl", "xcomp"})
    matrix_subjects = tuple(t for t in root_roles if t.dependency_relation == "nsubj")
    if (
        len(continuation) != 1
        or len(matrix_subjects) != 1
        or len(root_roles)
        != len(continuation)
        + len(matrix_subjects)
        + 1
        + sum(t.dependency_relation == "punct" for t in root_roles)
    ):
        return None
    (tail,) = continuation
    if (
        tail.start <= object_.end
        or tail.part_of_speech != "VERB"
        or not any(
            (t.dependency_relation, t.part_of_speech) == ("mark", "PART")
            for t in branches.get(tail.token_id, ())
        )
    ):
        return None
    predicate_branch = frozenset(dependency_subtree(predicate, branches))
    if any(
        (t.end > predicate.start or t.dependency_relation not in {"det", "compound", "punct"})
        for t in dependency_subtree(nominal, branches)
        if t != nominal and t not in predicate_branch
    ):
        return None
    if any(
        t != nominal and t.dependency_relation not in {"flat", "compound"}
        for t in branches.get(head.token_id, ())
    ):
        return None
    name_tokens = tuple(t for t in dependency_subtree(head, branches) if t.end <= subject.end)
    if source_exact_range(source, name_tokens, tokens) != subject:
        return None

    arguments = branches.get(predicate.token_id, ())
    if len(arguments) != 1:
        return None
    (argument,) = arguments
    if (argument.part_of_speech, argument.dependency_relation) != ("PROPN", "obl"):
        return None
    qualifiers = branches.get(argument.token_id, ())
    cases = tuple(
        t for t in qualifiers if (t.dependency_relation, t.part_of_speech) == ("case", "ADP")
    )
    if len(cases) != 1 or any(
        t not in cases and t.dependency_relation not in {"flat", "compound"} for t in qualifiers
    ):
        return None
    (case,) = cases
    if not (predicate.end <= case.start < case.end <= object_.start):
        return None
    if source[predicate.end : case.start].strip() or source[case.end : object_.start].strip():
        return None
    name = tuple(t for t in dependency_subtree(argument, branches) if t != case)
    if source_exact_range(source, name, tokens) != object_:
        return None
    return source_exact_range(source, (predicate, case), tokens)


def organization_class_range(
    source: str, tokens: tuple[EventEntityLinguisticToken, ...], focus: SourceRange
) -> SourceRange | None:
    """Bind a direct, indefinite nominal description to its exact organization."""
    from kotekomi_application.trigger_scope_split import REPORTING_PREDICATE_LEMMAS

    if (
        "?" in source
        or has_quotation_delimiter(source)
        or len({token.sentence_id for token in tokens}) != 1
    ):
        return None
    name = tuple(t for t in tokens if focus.start <= t.start < t.end <= focus.end)
    by_id = {t.token_id: t for t in tokens}
    graph = children_by_head(tokens)
    name_ids = {t.token_id for t in name}
    heads = tuple(t for t in name if t.head_token_id not in name_ids)
    if len(heads) != 1 or source_exact_range(source, name, tokens) != focus:
        return None
    (head,) = heads
    root = by_id.get(head.head_token_id or "")
    if (
        head.part_of_speech != "PROPN"
        or head.dependency_relation not in {"obj", "nsubj"}
        or root is None
        or (root.part_of_speech, root.dependency_relation) != ("VERB", "root")
        or root.lemma.casefold() in REPORTING_PREDICATE_LEMMAS
        or any(
            t.dependency_relation not in {"nsubj", "obj", "advcl", "punct"}
            for t in graph.get(root.token_id, ())
        )
    ):
        return None
    appos = tuple(t for t in graph.get(head.token_id, ()) if t.dependency_relation == "appos")
    if len(appos) != 1 or any(
        t not in appos and t.token_id not in name_ids for t in graph.get(head.token_id, ())
    ):
        return None
    (nominal,) = appos
    if nominal.part_of_speech != "NOUN":
        return None
    children = graph.get(nominal.token_id, ())
    adjunct = tuple(t for t in children if t.dependency_relation == "acl")
    articles = tuple(t for t in children if t.dependency_relation == "det")
    if (
        len(adjunct) > 1
        or len(articles) != 1
        or articles[0].lemma.casefold() not in {"a", "an"}
        or any(t.part_of_speech != "VERB" or t.start < nominal.end for t in adjunct)
    ):
        return None
    omitted: set[EventEntityLinguisticToken] = (
        set(dependency_subtree(adjunct[0], graph)) if adjunct else set()
    )
    phrase = tuple(
        t
        for t in dependency_subtree(nominal, graph)
        if t not in omitted and t.dependency_relation != "punct"
    )
    if any(
        t != nominal and t.dependency_relation not in {"det", "compound", "flat"} for t in phrase
    ):
        return None
    value = source_exact_range(source, phrase, tokens)
    if value is None or source[focus.end : value.start].strip() != ",":
        return None
    closing = max(t.end for t in (*phrase, *omitted))
    if closing != len(source.rstrip()) and source[closing:].lstrip()[:1] not in {",", "."}:
        return None
    # The observed following infinitive is a separate action, not a condition
    # on the apposition. Other adverbial clauses remain unresolved.
    subordinate = tuple(t for t in graph.get(root.token_id, ()) if t.dependency_relation == "advcl")
    if len(subordinate) > 1:
        return None
    for clause in subordinate:
        markers = tuple(
            t for t in graph.get(clause.token_id, ()) if t.dependency_relation == "mark"
        )
        if (
            clause.part_of_speech != "VERB"
            or clause.start <= closing
            or len(markers) != 1
            or markers[0].text.casefold() != "to"
            or not closing <= markers[0].start < clause.start
        ):
            return None
    return value
