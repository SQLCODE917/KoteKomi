"""Source-exact clausal objects shared by review and Assertion construction."""

import re
from dataclasses import dataclass
from itertools import pairwise

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_reporting import (
    has_quotation_delimiter,
    has_unowned_quotation_delimiter,
    quotation_confined_to,
    quotation_confined_to_predicate_content,
)
from kotekomi_application.semantic_proposition import GoverningClassification
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import source_named_subject
from kotekomi_application.trigger_dependencies import (
    additive_nominal_conjunct,
    announcement_clauses,
    children_by_head,
    citation_token_ids,
    dependency_subtree,
    direct_dependents,
    is_regular_past_verb,
    source_exact_range,
    trigger_head_token,
    unique_direct_dependent,
)


class ObjectComplementUnsupported(ValueError):
    """The object offers no completion this construction can represent."""


@dataclass(frozen=True)
class ProjectedReportContent:
    """Exact reported content and the detached quotation context not asserted with it."""

    phrase: SourceRange
    unasserted_context: SourceRange
    excluded_token_ids: frozenset[str]


@dataclass(frozen=True)
class ClauseContent:
    """Only the governing predicate makes a claim. Keep the inner wording intact."""

    phrase: SourceRange
    action_verb: SourceRange | None = None
    projected_report: ProjectedReportContent | None = None
    reported_subject_reference: SourceRange | None = None


# An xcomp can also express raising ("seems to") or take a different subject
# ("asked them to"). Admit only a known governor with no intervening object.
_INFINITIVE = frozenset(
    {
        "agree",
        "aim",
        "attempt",
        "choose",
        "decide",
        "decline",
        "fail",
        "hope",
        "intend",
        "manage",
        "offer",
        "plan",
        "pledge",
        "promise",
        "refuse",
        "resolve",
        "seek",
        "threaten",
        "try",
        "undertake",
        "vow",
    }
)
_GERUND = frozenset(
    {
        "acknowledge",
        "admit",
        "avoid",
        "consider",
        "contemplate",
        "deny",
        "finish",
        "postpone",
        "propose",
        "reject",
        "risk",
    }
)


def governed_action_controller(
    action: EventEntityLinguisticToken, tokens: tuple[EventEntityLinguisticToken, ...]
) -> EventEntityLinguisticToken | None:
    """Bind an open verbal complement to an existing subject-control governor."""
    if action.dependency_relation != "xcomp" or action.part_of_speech != "VERB":
        return None
    return next(
        (
            token
            for token in tokens
            if token.token_id == action.head_token_id
            and token.sentence_id == action.sentence_id
            and token.lemma.casefold() in _INFINITIVE | _GERUND
        ),
        None,
    )


def governed_action_source_ranges(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    governor: SourceRange,
    action: SourceRange,
    object_range: SourceRange,
) -> tuple[SourceRange, SourceRange] | None:
    """Show a unique controller and its exact clause for an unresolved governed action."""
    if any(
        source_text[span.start : span.end] != span.text for span in (governor, action, object_range)
    ):
        return None
    child = trigger_head_token(action.start, action.end, tokens)
    if child is None or (child.start, child.end) != (action.start, action.end):
        return None
    head = governed_action_controller(child, tokens)
    if (
        head is None
        or (head.start, head.end) != (governor.start, governor.end)
        or head.dependency_relation != "root"
        or head.head_token_id is not None
    ):
        return None
    dependents = direct_dependents(head, tokens)
    subjects = tuple(t for t in dependents if t.dependency_relation == "nsubj")
    if (
        len(subjects) != 1
        or tuple(t for t in dependents if t.dependency_relation == "xcomp") != (child,)
        or any(
            t.dependency_relation in {"obj", "iobj", "expl", "csubj"}
            or t.dependency_relation.startswith("nsubj:")
            for t in dependents
        )
    ):
        return None
    sentence = tuple(t for t in tokens if t.sentence_id == head.sentence_id)
    children = children_by_head(sentence)
    subject = dependency_subtree(subjects[0], children)
    subordinate = dependency_subtree(child, children)
    if any(
        t.dependency_relation.split(":")[0] in {"conj", "cc", "acl", "appos", "nsubj", "csubj"}
        for t in (*subject, *subordinate)
        if t != subjects[0]
    ):
        return None
    objects = tuple(t for t in direct_dependents(child, sentence) if t.dependency_relation == "obj")
    if (
        len(objects) != 1
        or source_exact_range(source_text, dependency_subtree(objects[0], children), sentence)
        != object_range
    ):
        return None
    controller = source_exact_range(source_text, subject, sentence)
    clause = source_exact_range(source_text, (*subject, head, *subordinate), sentence)
    if (
        controller is None
        or clause is None
        or clause.start != controller.start
        or not controller.end <= governor.start < action.start < object_range.start
    ):
        return None
    return controller, clause


def _action_verb(
    head: EventEntityLinguisticToken,
    clause: EventEntityLinguisticToken,
    words: tuple[EventEntityLinguisticToken, ...],
) -> SourceRange:
    """Check control and keep negation within the action it modifies."""
    prefix = tuple(t for t in words if t.start < clause.start)
    if (
        clause.part_of_speech != "VERB"
        or any(t.head_token_id != clause.token_id for t in prefix)
        or any(
            t.dependency_relation.split(":")[0]
            in {
                "nsubj",
                "csubj",
                "cc",
                "conj",
                "advcl",
                "acl",
                "ccomp",
                "xcomp",
                "parataxis",
                "punct",
                "aux",
                "cop",
                "expl",
            }
            or t.part_of_speech == "VERB"
            or (t.dependency_relation == "mark" and t not in prefix)
            for t in words
            if t != clause
        )
    ):
        raise ObjectComplementUnsupported("Expected one action with the governing subject.")
    markers = tuple((t.dependency_relation, t.text.casefold()) for t in prefix)
    to = ("mark", "to")
    neg = ("advmod", "not")
    lemma = head.lemma.casefold()
    infinitive = lemma in _INFINITIVE and markers in {(to,), (neg, to), (to, neg)}
    gerund = lemma in _GERUND and markers in {(), (neg,)} and clause.text.casefold().endswith("ing")
    if not (infinitive or gerund):
        raise ObjectComplementUnsupported("Unsupported action complement form.")
    return SourceRange(start=clause.start, end=clause.end, text=clause.text)


def _adjacent_clause_fragment(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    clause: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[tuple[EventEntityLinguisticToken, ...], SourceRange]:
    words = dependency_subtree(clause, children)
    if (
        words[0].start <= head.end
        or any(t.sentence_id != head.sentence_id for t in words)
        or any(
            a.end > b.start or source_text[a.end : b.start].strip()
            for a, b in pairwise((head, *words))
        )
    ):
        raise ObjectComplementUnsupported("Disconnected clause content.")
    fragment = source_exact_range(source_text, words, tokens)
    if fragment is None:
        raise ObjectComplementUnsupported("The clause overlaps another argument.")
    return words, fragment


def _detached_report_projection(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    clause: EventEntityLinguisticToken,
    words: tuple[EventEntityLinguisticToken, ...],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> ProjectedReportContent | None:
    """Keep a prospective that-clause, without assigning the trailing quoted appraisal."""
    dependents = direct_dependents(clause, tokens)
    auxiliaries = tuple(t for t in dependents if t.dependency_relation == "aux")
    tail_heads = tuple(t for t in dependents if t.dependency_relation == "advcl")
    if len(auxiliaries) != 1 or auxiliaries[0].text.casefold() != "would" or len(tail_heads) != 1:
        return None
    (tail_head,) = tail_heads
    tail_words = dependency_subtree(tail_head, children)
    if (
        tail_head.part_of_speech != "VERB"
        or tail_head.lemma.casefold() not in {"decry", "criticize"}
        or not tail_head.text.casefold().endswith("ing")
        or len(tail_words) < 5
        or tail_words[0].text != ","
        or tail_words[0].dependency_relation != "punct"
        or tail_words[0].head_token_id != tail_head.token_id
        or tail_words[1] != tail_head
        or words[-len(tail_words) :] != tail_words
    ):
        return None
    tail = source_exact_range(source_text, tail_words, tokens)
    if tail is None or not quotation_confined_to(
        source_text, tokens, tail, allow_owned_possessives=True
    ):
        return None
    delimiters = tuple(
        t for t in tail_words if t.part_of_speech == "PUNCT" and has_quotation_delimiter(t.text)
    )
    if len(delimiters) != 2 or delimiters[0] != tail_words[2] or delimiters[-1] != tail_words[-1]:
        return None
    opening, closing = delimiters
    if (
        source_text[tail_head.end : opening.start].strip()
        or any(
            t not in (tail_words[0], tail_head)
            and not opening.start <= t.start < t.end <= closing.end
            for t in tail_words
        )
        or any(
            t not in (tail_words[0], tail_head)
            and t.dependency_relation in {"nsubj", "csubj", "aux", "mark", "parataxis"}
            for t in direct_dependents(tail_head, tokens)
        )
    ):
        return None
    core_words = words[: -len(tail_words)]
    core = source_exact_range(source_text, core_words, tokens)
    if core is None or core.end != tail.start:
        return None
    return ProjectedReportContent(core, tail, frozenset(t.token_id for t in tail_words))


def _prospective_report_subject_reference(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    clause: EventEntityLinguisticToken,
    words: tuple[EventEntityLinguisticToken, ...],
) -> SourceRange | None:
    """One exact third-person subject of an owned prospective content clause."""
    arguments = direct_dependents(clause, tokens)
    subject = unique_direct_dependent(clause, tokens, "nsubj")
    auxiliary = unique_direct_dependent(clause, tokens, "aux")
    action = unique_direct_dependent(clause, tokens, "xcomp")
    if (
        subject is None
        or subject.part_of_speech != "PRON"
        or subject.text.casefold() not in {"he", "she", "it", "they"}
        or auxiliary is None
        or auxiliary.text.casefold() != "would"
        or words[1:4] != (subject, auxiliary, clause)
        or action is None
        or action.part_of_speech != "VERB"
        or len([t for t in arguments if t.dependency_relation in {"obj", "iobj"}]) != 1
        or any(
            t.dependency_relation not in {"mark", "nsubj", "aux", "obj", "iobj", "xcomp", "punct"}
            for t in arguments
        )
        or any(
            t not in (subject, auxiliary, clause, action)
            and (
                t.part_of_speech in {"PRON", "AUX"}
                or t.dependency_relation
                in {"neg", "advcl", "ccomp", "xcomp", "conj", "cc", "acl", "acl:relcl", "parataxis"}
            )
            for t in words
        )
        or has_unowned_quotation_delimiter(source_text, tokens)
    ):
        return None
    action_arguments = direct_dependents(action, tokens)
    marker = unique_direct_dependent(action, tokens, "mark")
    if (
        marker is None
        or marker.text.casefold() != "to"
        or sum(t.dependency_relation == "obj" for t in action_arguments) != 1
        or any(t.dependency_relation not in {"mark", "obj", "punct"} for t in action_arguments)
    ):
        return None
    return SourceRange(start=subject.start, end=subject.end, text=subject.text)


def derive_reported_that_clause(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    clause: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    allow_nominal_additive: bool = False,
) -> ClauseContent:
    """Bind an already-owned reporting carrier's exact adjacent that-clause.

    This is content of the reporting act, not an independently established fact.
    The caller owns admission of the carrier and its subject/scope.
    """
    if (
        clause.dependency_relation != "ccomp"
        or clause.head_token_id != head.token_id
        or head.part_of_speech != "VERB"
    ):
        raise ObjectComplementUnsupported("Expected one governed reporting complement.")
    words, fragment = _adjacent_clause_fragment(
        source_text=source_text, tokens=tokens, head=head, clause=clause, children=children
    )
    arguments = children.get(clause.token_id, ())
    markers = [t for t in arguments if t.dependency_relation == "mark"]
    additive: set[str] = set()
    if allow_nominal_additive:
        word_ids = {t.token_id for t in words}
        for t in words:
            if t != clause and t.dependency_relation == "conj":
                pair = additive_nominal_conjunct(t, tokens)
                if pair is None or any(q.token_id not in word_ids for q in pair):
                    raise ObjectComplementUnsupported(
                        "Reported coordination is not a closed nominal list."
                    )
                additive.update(q.token_id for q in pair)
        if any(t.dependency_relation == "cc" and t.token_id not in additive for t in words):
            raise ObjectComplementUnsupported("Reported coordination has no owned additive branch.")
    if (
        clause.part_of_speech != "VERB"
        or markers != [words[0]]
        or words[0].text.casefold() != "that"
        or sum(t.dependency_relation == "nsubj" for t in arguments) != 1
        or any(
            t.dependency_relation in {"conj", "parataxis", "ccomp"} and t.token_id not in additive
            for t in words
            if t != clause
        )
    ):
        raise ObjectComplementUnsupported("Expected a single adjacent that-clause.")
    # Citation markers can attach to the last name in a reported clause.
    text = re.sub(r"(?<=\.)\s*(?:\[\d+\]\s*)+$", "", fragment.text)
    projection = _detached_report_projection(source_text, tokens, clause, words, children)
    return ClauseContent(
        SourceRange(start=fragment.start, end=fragment.start + len(text), text=text),
        projected_report=projection,
        reported_subject_reference=(
            _prospective_report_subject_reference(source_text, tokens, clause, words)
            if head.lemma.casefold() == "announce" and projection is None
            else None
        ),
    )


def derive_clause_content(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    trigger_span: tuple[int, int],
    relative_time_clause_head_id: str | None = None,
) -> ClauseContent | None:
    """Derive the same contiguous object for preview and saved recomposition."""
    head = trigger_head_token(*trigger_span, tokens)
    if head is None:
        return None
    dependents = direct_dependents(head, tokens)
    reported = announcement_clauses(head, dependents)
    state_report = head.lemma.casefold() == "state" and is_regular_past_verb(head)
    if state_report:
        reported = tuple(t for t in dependents if t.dependency_relation == "ccomp")
    if reported:
        clauses = reported
    elif head.lemma.casefold() in _INFINITIVE | _GERUND and not any(
        t.dependency_relation in {"obj", "iobj"} for t in dependents
    ):
        clauses = tuple(t for t in dependents if t.dependency_relation == "xcomp")
    else:
        return None
    if not clauses:
        return None
    subjects = [t for t in dependents if t.dependency_relation == "nsubj"]
    if (
        head.dependency_relation != "root"
        or head.head_token_id is not None
        or head.part_of_speech != "VERB"
        or len(clauses) != 1
        or len(subjects) != 1
        or any(
            t not in (subjects[0], clauses[0])
            and t.dependency_relation != "punct"
            and not (
                t.dependency_relation == "advcl" and t.token_id == relative_time_clause_head_id
            )
            and not (reported and t.dependency_relation in {"obl", "obl:unmarked"})
            and not (
                (reported or relative_time_clause_head_id is not None)
                and t.dependency_relation == "discourse"
                and t.text.isdecimal()
            )
            for t in dependents
        )
    ):
        raise ObjectComplementUnsupported("Expected one independent governing action.")
    clause = clauses[0]
    children = children_by_head(tokens)
    if reported:
        auxiliary = unique_direct_dependent(clause, tokens, "aux") if state_report else None
        prospective = (
            auxiliary is not None
            and auxiliary.text.casefold() == "would"
            and not has_unowned_quotation_delimiter(source_text, tokens)
        )
        inner_subject = unique_direct_dependent(clause, tokens, "nsubj") if state_report else None
        quoted_progressive = (
            auxiliary is not None
            and auxiliary.text.casefold() in {"was", "were"}
            and clause.part_of_speech == "VERB"
            and clause.text.casefold().endswith("ing")
            and inner_subject is not None
            and inner_subject.part_of_speech == "PROPN"
        )
        if state_report and not (prospective or quoted_progressive):
            raise ObjectComplementUnsupported(
                "Expected exact unquoted prospective or closed quoted progressive stated content."
            )
        content = derive_reported_that_clause(
            source_text=source_text,
            tokens=tokens,
            head=head,
            clause=clause,
            children=children,
            allow_nominal_additive=state_report and prospective,
        )
        if state_report and not prospective:
            assert auxiliary is not None
            if content.projected_report is not None or not quotation_confined_to_predicate_content(
                source_text,
                tokens,
                content.phrase,
                after=auxiliary.end,
                predicate_start=clause.start,
            ):
                raise ObjectComplementUnsupported(
                    "Progressive stated content requires its exact closed predicate quotation."
                )
        return content
    words, fragment = _adjacent_clause_fragment(
        source_text=source_text, tokens=tokens, head=head, clause=clause, children=children
    )
    subject = dependency_subtree(subjects[0], children)
    if (
        subject[-1].end >= head.start
        or source_text[subject[-1].end : head.start].strip()
        or any(
            t.dependency_relation == "punct" and (t.text != "." or t.start < fragment.end)
            for t in dependents
        )
    ):
        raise ObjectComplementUnsupported("Expected a declarative action with a preceding subject.")
    return ClauseContent(fragment, _action_verb(head, clause, words))


@dataclass(frozen=True)
class GoverningClassificationContent:
    subject: SourceRange
    subject_name: SourceRange
    clause: ClauseContent
    scope: GoverningClassification
    excluded_token_ids: frozenset[str]


def _conditional_classification_consequence(
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[SourceRange, tuple[EventEntityLinguisticToken, ...]] | None:
    """Only a detached which-would-have relative clause may be left unasserted."""
    words = dependency_subtree(head, children)
    dependents = direct_dependents(head, tokens)
    prefix = tuple(t for t in words if t.end <= head.start)
    if (
        not is_regular_past_verb(head)
        or tuple((t.text.casefold(), t.dependency_relation) for t in prefix)
        != ((",", "punct"), ("which", "nsubj"), ("would", "aux"), ("have", "aux"))
        or any(t.head_token_id != head.token_id for t in prefix)
        or tuple(t.part_of_speech for t in prefix) != ("PUNCT", "PRON", "AUX", "AUX")
        or any(t.dependency_relation in {"conj", "cc", "parataxis", "ccomp"} for t in words)
        or tuple(t for t in dependents if t.dependency_relation == "nsubj") != (prefix[1],)
        or tuple(t for t in dependents if t.dependency_relation == "aux") != prefix[2:]
    ):
        return None
    span = source_exact_range(source_text, words, tokens)
    return (span, words) if span is not None else None


def derive_governing_classification_content(
    *,
    source_text: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    governor: EventEntityLinguisticToken,
) -> GoverningClassificationContent | None:
    """Bind a realized move to label, not an actual label or hypothetical consequence."""
    if (
        governor.dependency_relation != "root"
        or governor.head_token_id is not None
        or governor.lemma.casefold() != "move"
        or not is_regular_past_verb(governor)
    ):
        return None
    citations = citation_token_ids(source_text, tokens)
    children = children_by_head(tokens)
    subject_head = unique_direct_dependent(governor, tokens, "nsubj")
    action = unique_direct_dependent(governor, tokens, "advcl")
    if (
        subject_head is None
        or action is None
        or action.part_of_speech != "VERB"
        or action.lemma.casefold() != "label"
    ):
        return None
    named = source_named_subject(source_text, subject_head, tokens, children)
    if named is None:
        return None
    subject, name = named
    additions = tuple(
        t for t in direct_dependents(governor, tokens) if t.dependency_relation == "advmod"
    )
    if len(additions) > 1 or any(
        t.part_of_speech != "ADV" or t.lemma.casefold() not in {"also", "additionally"}
        for t in additions
    ):
        return None
    if any(
        t not in (subject_head, action, *additions)
        and t.token_id not in citations
        and (t.dependency_relation != "punct" or t.text != ".")
        for t in direct_dependents(governor, tokens)
    ):
        return None
    marker = unique_direct_dependent(action, tokens, "mark")
    target = unique_direct_dependent(action, tokens, "obj")
    designation = unique_direct_dependent(action, tokens, "xcomp")
    if (
        marker is None
        or marker.text.casefold() != "to"
        or target is None
        or target.part_of_speech != "PROPN"
        or designation is None
        or designation.part_of_speech != "NOUN"
        or any(t not in (marker, target, designation) for t in direct_dependents(action, tokens))
    ):
        return None
    target_words = dependency_subtree(target, children)
    if any(
        t.part_of_speech != "PROPN"
        or (t != target and t.dependency_relation not in {"flat", "compound"})
        for t in target_words
    ):
        return None
    relative = tuple(
        t for t in direct_dependents(designation, tokens) if t.dependency_relation == "acl:relcl"
    )
    if len(relative) > 1:
        return None
    consequence = None
    excluded: tuple[EventEntityLinguisticToken, ...] = ()
    if relative:
        conditional = _conditional_classification_consequence(
            source_text, tokens, relative[0], children
        )
        if conditional is None:
            return None
        consequence, excluded = conditional
    designation_words = tuple(
        t for t in dependency_subtree(designation, children) if t not in excluded
    )
    if any(
        t != designation and t.dependency_relation not in {"det", "compound", "amod", "punct"}
        for t in designation_words
    ):
        return None
    determiner = unique_direct_dependent(designation, tokens, "det")
    designation_range = source_exact_range(source_text, designation_words, tokens)
    if (
        determiner is None
        or determiner.lemma.casefold() not in {"a", "an"}
        or designation_range is None
        or sum(t.dependency_relation == "punct" for t in designation_words) != 2
        or not has_quotation_delimiter(designation_range.text)
        or not quotation_confined_to(source_text, tokens, designation_range)
    ):
        return None
    phrase = source_exact_range(
        source_text, (marker, action, *target_words, *designation_words), tokens
    )
    additive = source_exact_range(source_text, additions, tokens) if additions else None
    if (
        phrase is None
        or subject.end > governor.start
        or governor.end >= phrase.start
        or source_text[governor.end : phrase.start].strip()
        or not marker.end <= action.start < action.end <= target_words[0].start
        or target_words[-1].end > designation_range.start
        or any(
            source_text[a.end : b.start].strip()
            for a, b in pairwise((marker, action, *target_words, *designation_words))
        )
        or (
            additive is not None
            and not subject.end < additive.start < additive.end < governor.start
        )
        or (
            consequence is not None
            and (phrase.end != consequence.start or not consequence.text.startswith(","))
        )
    ):
        return None
    if any(
        t.part_of_speech != "PUNCT"
        and t.token_id not in citations
        and t not in excluded
        and t != governor
        and t not in additions
        and not any(span.start <= t.start < t.end <= span.end for span in (subject, phrase))
        for t in tokens
    ):
        return None
    return GoverningClassificationContent(
        subject,
        name,
        ClauseContent(phrase, SourceRange(start=action.start, end=action.end, text=action.text)),
        GoverningClassification(
            classification=designation_range, additive=additive, conditional_consequence=consequence
        ),
        citations | frozenset(t.token_id for t in excluded),
    )
