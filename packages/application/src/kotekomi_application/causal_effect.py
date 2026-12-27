"""Bind a realized source causative to its exact literal cause and controlled actor."""

from dataclasses import dataclass

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.quoted_reporting import has_quotation_delimiter
from kotekomi_application.semantic_proposition import CausalEffectScope
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    dependency_subtree,
    direct_dependents,
    is_regular_past_verb,
    source_exact_range,
    unique_direct_dependent,
)


@dataclass(frozen=True)
class CausalEffect:
    controller: SourceRange
    object: SourceRange
    scope: CausalEffectScope


def _literal_cause(
    source: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    governor: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> SourceRange | None:
    head = unique_direct_dependent(governor, tokens, "nsubj")
    if head is None or head.part_of_speech != "NOUN":
        return None
    phrase = dependency_subtree(head, children)
    if any(t != head and t.dependency_relation not in {"det", "compound", "amod"} for t in phrase):
        return None
    return source_exact_range(source, phrase, tokens)


def _controller_name(
    source: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[SourceRange, EventEntityLinguisticToken | None] | None:
    """Keep the proper name, not a role-only possessor or its detached description."""
    if head.part_of_speech != "PROPN":
        return None
    apps = tuple(t for t in children.get(head.token_id, ()) if t.dependency_relation == "appos")
    if len(apps) > 1:
        return None
    app = apps[0] if apps else None
    detached: set[str] = {t.token_id for t in dependency_subtree(app, children)} if app else set()
    name = tuple(t for t in dependency_subtree(head, children) if t.token_id not in detached)
    if any(
        t != head
        and not (
            (t.part_of_speech == "PROPN" and t.dependency_relation in {"flat", "compound"})
            or (
                t.part_of_speech == "NUM"
                and t.dependency_relation in {"compound", "nummod"}
                and t.head_token_id == head.token_id
                and t.end <= head.start
            )
        )
        for t in name
    ):
        return None
    selected = source_exact_range(source, name, tokens)
    return (selected, app) if selected else None


def _detached_context(
    source: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    controller: SourceRange,
    app: EventEntityLinguisticToken,
    action: EventEntityLinguisticToken,
    marker: EventEntityLinguisticToken,
) -> SourceRange | None:
    """Prove the closing comma owns the nominal context, not the following effect.

    Stanza sometimes attaches the following infinitive to the participial adjunct
    inside the apposition. Only the exact comma-closed nominal geometry may
    corroborate the matrix object as the effect's controller in that case.
    """
    if app.part_of_speech != "NOUN":
        return None
    app_children = children.get(app.token_id, ())
    articles = tuple(t for t in app_children if t.dependency_relation == "det")
    modifiers = tuple(t for t in app_children if t.dependency_relation == "acl")
    if (
        len(articles) != 1
        or articles[0].text.casefold() not in {"a", "an"}
        or len(modifiers) > 1
        or any(t.part_of_speech != "VERB" for t in modifiers)
        or any(
            t.dependency_relation not in {"det", "compound", "amod", "acl", "punct"}
            for t in app_children
        )
    ):
        return None
    action_ids = {t.token_id for t in dependency_subtree(action, children)}
    app_branch = tuple(t for t in dependency_subtree(app, children) if t.token_id not in action_ids)
    if any(
        t.part_of_speech == "VERB"
        and t not in modifiers
        or t.dependency_relation
        in {
            "nsubj",
            "csubj",
            "ccomp",
            "xcomp",
            "conj",
            "cc",
            "aux",
            "cop",
            "neg",
            "advcl",
            "acl:relcl",
        }
        for t in app_branch
    ):
        return None
    text = source[controller.end : marker.start].rstrip()
    if not text.startswith(",") or not text.endswith(",") or len(text) < 3:
        return None
    end = controller.end + len(text)
    actual = {
        t.token_id
        for t in tokens
        if controller.end <= t.start < t.end <= end and t.part_of_speech != "PUNCT"
    }
    if actual != {t.token_id for t in app_branch if t.part_of_speech != "PUNCT"}:
        return None
    return SourceRange(start=controller.end, end=end, text=text)


def derive_causal_effect(
    source: str,
    tokens: tuple[EventEntityLinguisticToken, ...],
    action: EventEntityLinguisticToken,
) -> CausalEffect | None:
    """Admit one affirmed matrix 'caused X to Y' with a complete nominal object."""
    if (
        action.part_of_speech != "VERB"
        or action.dependency_relation not in {"xcomp", "advcl"}
        or action.text.casefold() != action.lemma.casefold()
        or has_quotation_delimiter(source)
    ):
        return None
    roots = tuple(t for t in tokens if t.dependency_relation == "root")
    if len(roots) != 1:
        return None
    (governor,) = roots
    if governor.lemma.casefold() != "cause" or not is_regular_past_verb(governor):
        return None
    graph = children_by_head(tokens)
    root_roles = tuple(
        t for t in direct_dependents(governor, tokens) if t.part_of_speech != "PUNCT"
    )
    controllers = tuple(t for t in root_roles if t.dependency_relation in {"obj", "iobj"})
    cause = _literal_cause(source, tokens, governor, graph)
    if cause is None or len(controllers) != 1:
        return None
    (controlled,) = controllers
    if any(
        t != controlled and t != action and t.dependency_relation != "nsubj" for t in root_roles
    ):
        return None
    named = _controller_name(source, tokens, controlled, graph)
    marker = unique_direct_dependent(action, tokens, "mark")
    object_head = unique_direct_dependent(action, tokens, "obj")
    if (
        named is None
        or marker is None
        or marker.part_of_speech != "PART"
        or marker.text.casefold() != "to"
        or object_head is None
        or object_head.part_of_speech != "NOUN"
        or any(
            t != marker and t != object_head and t.part_of_speech != "PUNCT"
            for t in direct_dependents(action, tokens)
        )
    ):
        return None
    controller, app = named
    context = None
    if app is None:
        if action.head_token_id != governor.token_id or action.dependency_relation != "xcomp":
            return None
    else:
        if action.dependency_relation != "advcl":
            return None
        if action.head_token_id != governor.token_id and not any(
            t.token_id == action.head_token_id and t.dependency_relation == "acl"
            for t in graph.get(app.token_id, ())
        ):
            return None
        context = _detached_context(source, tokens, graph, controller, app, action, marker)
        if context is None:
            return None
    object_tokens = dependency_subtree(object_head, graph)
    if any(
        t.part_of_speech in {"VERB", "AUX", "PRON"}
        or (
            t != object_head
            and t.dependency_relation
            not in {
                "det",
                "amod",
                "compound",
                "flat",
                "nmod",
                "nmod:poss",
                "nmod:unmarked",
                "case",
                "nummod",
                "obj",
                "acl",
                "punct",
            }
        )
        or (t.dependency_relation == "acl" and t.part_of_speech != "ADJ")
        for t in object_tokens
    ):
        return None
    object_range = source_exact_range(source, object_tokens, tokens)
    if object_range is None or not (
        cause.end
        <= governor.start
        < governor.end
        <= controller.start
        < controller.end
        <= marker.start
        < marker.end
        <= action.start
        < action.end
        <= object_range.start
    ):
        return None
    scope = CausalEffectScope(
        cause=cause,
        governor=SourceRange(start=governor.start, end=governor.end, text=governor.text),
        marker=SourceRange(start=marker.start, end=marker.end, text=marker.text),
        appositive_context=context,
    )
    return CausalEffect(controller=controller, object=object_range, scope=scope)
