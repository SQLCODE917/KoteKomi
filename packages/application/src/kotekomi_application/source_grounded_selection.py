"""Deterministic, model-free source-grounded Constituent selection (R19).

The selector derives each required content role (subject or object) from the
trigger head's dependents or an exact pair of roles spanning multiple heads.
It reduces each role to its canonical boundary and selects one
eligible Candidate per realized role (one per conjunct for a ``conj``
coordination). It never reads a model answer, never substitutes the frozen
Reference selected set, and never reads a reviewed ``expected_source_range`` or
``canonical_candidate_label``. Selection is by reduction to the canonical
boundary — never by longest span.
"""

from __future__ import annotations

import hashlib
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from kotekomi_application.coordinated_subjects import explicit_subject_group
from kotekomi_application.decontextualization_composition import (
    DecontextualizationRoleKind,
    ObjectComplementUnsupported,
    derive_nominal_list_object_completion,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.exact_argument_interpretation import (
    validate_exact_argument_interpretation,
)
from kotekomi_application.nominal_predicate import derive_bound_arguments
from kotekomi_application.parser_constituent_candidate_generation import (
    ConstituentCandidateInventory,
    ConstituentSelectionAnswer,
    ConstituentSelectionStatus,
    ParserConstituent,
)
from kotekomi_application.recipient_roles import RecipientArguments
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.subject_names import is_honorific, name_after_subject_title
from kotekomi_application.trigger_dependencies import (
    children_by_head,
    direct_dependents,
    trigger_head_token,
)

_SHA256 = r"^[a-f0-9]{64}$"
_EventId = Annotated[
    str, Field(pattern=r"^(?:(?:TGE|AHE)-[0-9]{3}|sge_[A-Za-z0-9][A-Za-z0-9_-]*)$")
]

_SUBJECT_DEPENDENCY_RELATIONS = frozenset({"nsubj", "nsubj:pass"})
_OBJECT_DEPENDENCY_RELATIONS = frozenset({"obj", "iobj"})
_REQUIRED_CONTENT_RELATIONS = frozenset({"det", "amod", "flat", "nmod:poss"})
_OPTIONAL_CONTENT_RELATIONS = frozenset(
    {"case", "mark", "acl", "advmod", "aux", "cop", "neg", "punct", "nmod"}
)
_COORDINATION_RELATIONS = frozenset({"conj", "cc"})
_COMPLETION_CONTENT_RELATIONS = frozenset(
    {
        "det",
        "amod",
        "compound",
        "compound:prt",
        "flat",
        "nummod",
        "punct",
        "case",
        "fixed",
        "nmod",
        "nmod:poss",
    }
)


class SourceGroundedSelectionStatus(StrEnum):
    """Terminal state of one deterministic source-grounded selection."""

    SELECTED = "selected"
    EMPTY = "empty"
    BOUNDARY_GAP = "boundary_gap"


class SourceGroundedBoundaryGap(StrEnum):
    """Typed reason the canonical-boundary reduction did not select a Candidate."""

    NO_COVERING_CANDIDATE = "no_covering_candidate"
    MULTI_HEAD_AMBIGUITY = "multi_head_ambiguity"
    UNTERMINATED_TIE = "unterminated_tie"
    UNSUPPORTED_RELATION = "unsupported_relation"


class SourceGroundedConjunctSelection(BaseModel):
    """One conjunct's canonical boundary and its selected Candidate."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    canonical_boundary: SourceRange
    selected_label: Annotated[str, Field(pattern=r"^C[1-9][0-9]*$")]


class SourceGroundedRoleSelection(BaseModel):
    """One realized content role reduced to its canonical selection."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    role: DecontextualizationRoleKind
    argument_head_token_id: Annotated[str, Field(pattern=r"^t[1-9][0-9]*$")]
    conjuncts: tuple[SourceGroundedConjunctSelection, ...]


class SourceGroundedSelectionResult(BaseModel):
    """One Event's production selection or a typed boundary gap."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    event_id: _EventId
    status: SourceGroundedSelectionStatus
    answer: ConstituentSelectionAnswer | None = None
    boundary_gap: SourceGroundedBoundaryGap | None = None
    realized_roles: tuple[SourceGroundedRoleSelection, ...] = ()

    @model_validator(mode="after")
    def validate_contract(self):
        if self.status is SourceGroundedSelectionStatus.SELECTED:
            if self.answer is None or self.boundary_gap is not None or not self.realized_roles:
                raise ValueError("A selected result requires an answer, roles, and no gap.")
        elif self.status is SourceGroundedSelectionStatus.EMPTY:
            if self.answer is None or self.boundary_gap is not None or self.realized_roles:
                raise ValueError("An empty result requires a NONE answer and no roles or gap.")
        elif self.boundary_gap is None or self.answer is not None:
            raise ValueError("A boundary-gap result requires a gap and no answer.")
        return self


class SourceGroundedSelectionError(ValueError):
    """One deterministic selection failed at the canonical-boundary reduction."""

    def __init__(self, gap: SourceGroundedBoundaryGap) -> None:
        super().__init__(f"Source-grounded selection boundary gap: {gap.value}")
        self.gap = gap


def _is_required_content(token: EventEntityLinguisticToken) -> bool:
    if token.dependency_relation == "compound":
        return token.part_of_speech == "PROPN"
    return token.dependency_relation in _REQUIRED_CONTENT_RELATIONS


def _is_optional_content(token: EventEntityLinguisticToken) -> bool:
    if token.dependency_relation == "compound":
        return token.part_of_speech != "PROPN"
    return token.dependency_relation in _OPTIONAL_CONTENT_RELATIONS


def _is_supported_direct_dependent(token: EventEntityLinguisticToken) -> bool:
    """Return whether one argument-head dependent uses a supported relation."""
    if token.dependency_relation in _COORDINATION_RELATIONS:
        return True
    return _is_required_content(token) or _is_optional_content(token)


def _conjuncts(
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> tuple[EventEntityLinguisticToken, ...]:
    """Return every conjunct of a coordination, the first conjunct first."""
    conjunct_tokens: list[EventEntityLinguisticToken] = [head]
    for dependent in children.get(head.token_id, ()):
        if dependent.dependency_relation == "conj":
            conjunct_tokens.append(dependent)
    return tuple(conjunct_tokens)


def _canonical_boundary_tokens(
    head: EventEntityLinguisticToken,
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> frozenset[str]:
    """Reduce one argument head to its required-content canonical-boundary tokens."""
    included: set[str] = {head.token_id}
    pending: list[EventEntityLinguisticToken] = [head]
    while pending:
        parent = pending.pop()
        for dependent in children.get(parent.token_id, ()):
            if not _is_required_content(dependent) or dependent.token_id in included:
                continue
            included.add(dependent.token_id)
            pending.append(dependent)
            if dependent.dependency_relation == "nmod:poss":
                for child in children.get(dependent.token_id, ()):
                    if child.dependency_relation == "case":
                        included.add(child.token_id)
    return frozenset(included)


def _source_range(
    source_text: str,
    token_ids: frozenset[str],
    tokens_by_id: dict[str, EventEntityLinguisticToken],
) -> SourceRange:
    ordered = sorted(
        (tokens_by_id[token_id] for token_id in token_ids), key=lambda item: (item.start, item.end)
    )
    for token in ordered:
        if source_text[token.start : token.end] != token.text:
            raise ValueError("Source-grounded boundary token offsets drifted from source text.")
    return SourceRange(
        start=ordered[0].start,
        end=ordered[-1].end,
        text=source_text[ordered[0].start : ordered[-1].end],
    )


def _span_equals(constituent: ParserConstituent, boundary: SourceRange) -> bool:
    return (
        constituent.constituent_range.start == boundary.start
        and constituent.constituent_range.end == boundary.end
    )


def _span_covers(constituent: ParserConstituent, boundary: SourceRange) -> bool:
    return (
        constituent.constituent_range.start <= boundary.start
        and boundary.end <= constituent.constituent_range.end
    )


def _label_for(inventory: ConstituentCandidateInventory, constituent: ParserConstituent) -> str:
    for ordinal, item in enumerate(inventory.constituents, 1):
        if item.constituent_id == constituent.constituent_id:
            return f"C{ordinal}"
    raise ValueError("Selected constituent is absent from the Candidate inventory.")


def _completion_is_permitted(
    *,
    candidate: ParserConstituent,
    boundary: SourceRange,
    tokens_by_id: dict[str, EventEntityLinguisticToken],
    allow_descriptive_title: bool = False,
) -> bool:
    """Return whether one covering candidate only completes the role's own noun phrase.

    The candidate may add noun-phrase content that is inside it: determiners,
    modifiers, compounds, punctuation, and at most one prepositional complement
    rooted directly in the canonical boundary tokens. A subject may add one nominal
    descriptive title with its noun complements. Any clause, appositive,
    coordination, or adverbial material leaves the candidate unsuitable.
    """
    boundary_ids = _boundary_token_ids(boundary, tokens_by_id)
    candidate_ids = frozenset(candidate.token_ids)
    extras = candidate_ids - boundary_ids
    if not extras or not boundary_ids <= candidate_ids:
        return False
    selected = [tokens_by_id[token_id] for token_id in candidate_ids]
    start = min(token.start for token in selected)
    end = max(token.end for token in selected)
    # A covering span must not hide a token assigned to a different role.
    if any(
        token.start < end and start < token.end and token.token_id not in candidate_ids
        for token in tokens_by_id.values()
    ):
        return False
    sentence_ids = {tokens_by_id[token_id].sentence_id for token_id in boundary_ids}
    outer_complements: set[str] = set()
    title_ids = {
        token_id for token_id in extras if tokens_by_id[token_id].dependency_relation == "nmod:desc"
    }
    if title_ids and (
        not allow_descriptive_title
        or len(title_ids) != 1
        or any(
            tokens_by_id[token_id].part_of_speech != "NOUN"
            or tokens_by_id[token_id].head_token_id not in boundary_ids
            for token_id in title_ids
        )
    ):
        return False
    for token_id in extras:
        current_id = token_id
        visited: set[str] = set()
        outer_complement: str | None = None
        while current_id not in boundary_ids:
            if current_id not in extras or current_id in visited:
                return False
            visited.add(current_id)
            token = tokens_by_id[current_id]
            if (
                (
                    token.dependency_relation not in _COMPLETION_CONTENT_RELATIONS
                    and current_id not in title_ids
                )
                or token.sentence_id not in sentence_ids
                or token.head_token_id is None
            ):
                return False
            if token.dependency_relation == "nmod":
                if not any(
                    child.head_token_id == current_id and child.dependency_relation == "case"
                    for child in selected
                ):
                    return False
                outer_complement = current_id
            current_id = token.head_token_id
        if outer_complement is not None:
            outer_complements.add(outer_complement)
    return len(outer_complements) <= 1


def _boundary_token_ids(
    boundary: SourceRange, tokens_by_id: dict[str, EventEntityLinguisticToken]
) -> frozenset[str]:
    return frozenset(
        token_id
        for token_id, token in tokens_by_id.items()
        if boundary.start <= token.start and token.end <= boundary.end
    )


def _select_conjunct(
    *,
    head: EventEntityLinguisticToken,
    trigger_head: EventEntityLinguisticToken,
    inventory: ConstituentCandidateInventory,
    source_text: str,
    tokens_by_id: dict[str, EventEntityLinguisticToken],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> SourceGroundedConjunctSelection:
    # REQ-BND-04: an unlisted relation on the argument head is a boundary gap.
    for dependent in children.get(head.token_id, ()):
        if (
            head.dependency_relation in _SUBJECT_DEPENDENCY_RELATIONS
            and dependent.dependency_relation == "nmod:desc"
        ):
            continue
        if (
            head.dependency_relation in _OBJECT_DEPENDENCY_RELATIONS
            and dependent.dependency_relation == "appos"
        ):
            # ObjectContentCompletion validates the description after core selection.
            continue
        if not _is_supported_direct_dependent(dependent):
            raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNSUPPORTED_RELATION)

    required = _canonical_boundary_tokens(head, children)
    candidates = [
        item
        for item in inventory.constituents
        if head.token_id in item.token_ids and trigger_head.token_id not in item.token_ids
    ]
    titles = [
        token
        for token in children.get(head.token_id, ())
        if token.dependency_relation == "nmod:desc"
    ]
    if any(is_honorific(title) for title in titles):
        if len(titles) != 1 or children.get(titles[0].token_id):
            raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNSUPPORTED_RELATION)
        boundary = _source_range(
            source_text,
            required | {titles[0].token_id},
            tokens_by_id,
        )
        if name_after_subject_title(boundary, tokens_by_id.values()) is None:
            raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNSUPPORTED_RELATION)
        return _exact_conjunct(head, boundary, inventory)
    boundary = _source_range(source_text, required, tokens_by_id)
    if titles:
        title_ids: set[str] = set()
        pending = list(titles)
        while pending:
            token = pending.pop()
            if token.token_id in title_ids:
                raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNSUPPORTED_RELATION)
            title_ids.add(token.token_id)
            pending.extend(children.get(token.token_id, ()))
        if len(titles) != 1 or not any(
            title_ids <= set(candidate.token_ids)
            and _completion_is_permitted(
                candidate=candidate,
                boundary=boundary,
                tokens_by_id=tokens_by_id,
                allow_descriptive_title=True,
            )
            for candidate in candidates
        ):
            raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNSUPPORTED_RELATION)
    if head.dependency_relation == "obj":
        try:
            completion = derive_nominal_list_object_completion(
                event_id=inventory.event_id,
                source_text=source_text,
                tokens=tuple(tokens_by_id.values()),
                selected=boundary,
                object_head=head,
                trigger=trigger_head,
            )
        except ObjectComplementUnsupported:
            raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNTERMINATED_TIE) from None
        if completion is not None:
            full = completion.completed_range
            extended = [
                item
                for item in candidates
                if _span_covers(item, boundary) and item.constituent_range.end > boundary.end
            ]
            if (
                len(extended) != 1
                or extended[0].constituent_range != full
                or frozenset(extended[0].token_ids) != _boundary_token_ids(full, tokens_by_id)
            ):
                raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNTERMINATED_TIE)
            return SourceGroundedConjunctSelection(
                canonical_boundary=full, selected_label=_label_for(inventory, extended[0])
            )
    equal = [item for item in candidates if _span_equals(item, boundary)]
    if len(equal) == 1:
        return SourceGroundedConjunctSelection(
            canonical_boundary=boundary, selected_label=_label_for(inventory, equal[0])
        )
    covering = [item for item in candidates if _span_covers(item, boundary)]
    if not covering:
        raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.NO_COVERING_CANDIDATE)
    if (
        len(covering) == 1
        and covering[0].constituent_range
        == _source_range(source_text, frozenset(covering[0].token_ids), tokens_by_id)
        and _completion_is_permitted(
            candidate=covering[0],
            boundary=boundary,
            tokens_by_id=tokens_by_id,
            allow_descriptive_title=head.dependency_relation in _SUBJECT_DEPENDENCY_RELATIONS,
        )
    ):
        return SourceGroundedConjunctSelection(
            canonical_boundary=covering[0].constituent_range,
            selected_label=_label_for(inventory, covering[0]),
        )
    raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.UNTERMINATED_TIE)


def _realize_role(
    *,
    role: DecontextualizationRoleKind,
    role_head: EventEntityLinguisticToken,
    trigger_head: EventEntityLinguisticToken,
    inventory: ConstituentCandidateInventory,
    source_text: str,
    tokens_by_id: dict[str, EventEntityLinguisticToken],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
) -> SourceGroundedRoleSelection:
    """Reduce one realized role to its per-conjunct canonical selections."""
    selections = tuple(
        _select_conjunct(
            head=conjunct,
            trigger_head=trigger_head,
            inventory=inventory,
            source_text=source_text,
            tokens_by_id=tokens_by_id,
            children=children,
        )
        for conjunct in _conjuncts(role_head, children)
    )
    return SourceGroundedRoleSelection(
        role=role,
        argument_head_token_id=role_head.token_id,
        conjuncts=selections,
    )


def _exact_conjunct(
    head: EventEntityLinguisticToken,
    boundary: SourceRange,
    inventory: ConstituentCandidateInventory,
) -> SourceGroundedConjunctSelection:
    matches = [
        item
        for item in inventory.constituents
        if head.token_id in item.token_ids and item.constituent_range == boundary
    ]
    if len(matches) != 1:
        raise SourceGroundedSelectionError(SourceGroundedBoundaryGap.NO_COVERING_CANDIDATE)
    return SourceGroundedConjunctSelection(
        canonical_boundary=boundary, selected_label=_label_for(inventory, matches[0])
    )


def _exact_role(
    role: DecontextualizationRoleKind,
    head: EventEntityLinguisticToken,
    boundary: SourceRange,
    inventory: ConstituentCandidateInventory,
) -> SourceGroundedRoleSelection:
    """A bound role requires the whole phrase, never a neighboring or wider Candidate."""
    selected = _exact_conjunct(head, boundary, inventory)
    return SourceGroundedRoleSelection(
        role=role, argument_head_token_id=head.token_id, conjuncts=(selected,)
    )


def select_source_grounded_constituents(
    *,
    review_recipient: bool = False,
    event_id: str,
    source_text: str,
    inventory: ConstituentCandidateInventory,
    trigger_head_start: int,
    trigger_head_end: int,
    tokens: tuple[EventEntityLinguisticToken, ...],
) -> SourceGroundedSelectionResult:
    """Select one Candidate per realized role, including validated shared roles."""
    if inventory.event_id != event_id:
        raise ValueError("Source-grounded selection received an inventory for another Event.")
    if hashlib.sha256(source_text.encode()).hexdigest() != inventory.source_text_sha256:
        raise ValueError("Source-grounded selection source digest drifted from its text.")

    head = trigger_head_token(trigger_head_start, trigger_head_end, tokens)
    if head is None:
        return SourceGroundedSelectionResult(
            event_id=event_id,
            status=SourceGroundedSelectionStatus.BOUNDARY_GAP,
            boundary_gap=SourceGroundedBoundaryGap.MULTI_HEAD_AMBIGUITY,
        )

    dependents = direct_dependents(head, tokens)
    children = children_by_head(tokens)
    tokens_by_id = {token.token_id: token for token in tokens}
    exact = inventory.exact_arguments
    if exact is not None:
        if exact.predicate_head_token_id != head.token_id:
            raise ValueError("Stored exact arguments belong to another predicate head.")
        validate_exact_argument_interpretation(
            interpretation=exact,
            source_text=source_text,
            tokens=tokens,
        )
        try:
            exact_roles = tuple(
                _exact_role(
                    role,
                    tokens_by_id[head_id],
                    boundary,
                    inventory,
                )
                for role, head_id, boundary in (
                    (
                        DecontextualizationRoleKind.SUBJECT,
                        exact.subject_head_token_id,
                        exact.subject,
                    ),
                    (
                        DecontextualizationRoleKind.OBJECT,
                        exact.object_head_token_id,
                        exact.object,
                    ),
                )
            )
        except SourceGroundedSelectionError as error:
            return SourceGroundedSelectionResult(
                event_id=event_id,
                status=SourceGroundedSelectionStatus.BOUNDARY_GAP,
                boundary_gap=error.gap,
            )
        answer_targets = {
            conjunct.selected_label
            for role_selection in exact_roles
            for conjunct in role_selection.conjuncts
        }
        indexes = tuple(
            ordinal
            for ordinal, item in enumerate(inventory.constituents, 1)
            if _label_for(inventory, item) in answer_targets
        )
        return SourceGroundedSelectionResult(
            event_id=event_id,
            status=SourceGroundedSelectionStatus.SELECTED,
            answer=ConstituentSelectionAnswer(
                event_id=event_id,
                status=ConstituentSelectionStatus.SELECTED,
                selected_label_indexes=indexes,
            ),
            realized_roles=exact_roles,
        )

    subject_heads = tuple(
        token for token in dependents if token.dependency_relation in _SUBJECT_DEPENDENCY_RELATIONS
    )
    object_heads = tuple(
        token for token in dependents if token.dependency_relation in _OBJECT_DEPENDENCY_RELATIONS
    )

    bound = derive_bound_arguments(
        head, tokens, children, source_text, review_recipient=review_recipient
    )
    if not subject_heads and not object_heads and bound is None:
        return SourceGroundedSelectionResult(
            event_id=event_id,
            status=SourceGroundedSelectionStatus.EMPTY,
            answer=ConstituentSelectionAnswer(
                event_id=event_id,
                status=ConstituentSelectionStatus.NONE,
                selected_label_indexes=(),
            ),
        )

    realized_roles: list[SourceGroundedRoleSelection] = []
    answer_targets: set[str] = set()

    if isinstance(bound, RecipientArguments):
        # A bound construction owns both roles, including any indirect object.
        subject_heads = ()
        object_heads = ()
    if len(subject_heads) > 1 or len(object_heads) > 1:
        return SourceGroundedSelectionResult(
            event_id=event_id,
            status=SourceGroundedSelectionStatus.BOUNDARY_GAP,
            boundary_gap=SourceGroundedBoundaryGap.MULTI_HEAD_AMBIGUITY,
        )

    try:
        if bound is not None:
            realized_roles.extend(
                (
                    _exact_role(
                        DecontextualizationRoleKind.SUBJECT,
                        bound.subject,
                        bound.subject_range,
                        inventory,
                    ),
                    _exact_role(
                        DecontextualizationRoleKind.OBJECT,
                        bound.object_head,
                        bound.object_range,
                        inventory,
                    ),
                )
            )
        group = explicit_subject_group(source_text, head, tokens)
        if (
            subject_heads
            and group is not None
            and not all(
                any(item.constituent_range == member.phrase for item in inventory.constituents)
                for member in group.members
            )
        ):
            # A dependency subtree can cover the entire list but omit a titled conjunct.
            realized_roles.append(
                _exact_role(
                    DecontextualizationRoleKind.SUBJECT, subject_heads[0], group.phrase, inventory
                )
            )
        elif subject_heads:
            realized_roles.append(
                _realize_role(
                    role=DecontextualizationRoleKind.SUBJECT,
                    role_head=subject_heads[0],
                    trigger_head=head,
                    inventory=inventory,
                    source_text=source_text,
                    tokens_by_id=tokens_by_id,
                    children=children,
                )
            )
        if object_heads:
            realized_roles.append(
                _realize_role(
                    role=DecontextualizationRoleKind.OBJECT,
                    role_head=object_heads[0],
                    trigger_head=head,
                    inventory=inventory,
                    source_text=source_text,
                    tokens_by_id=tokens_by_id,
                    children=children,
                )
            )
    except SourceGroundedSelectionError as error:
        return SourceGroundedSelectionResult(
            event_id=event_id,
            status=SourceGroundedSelectionStatus.BOUNDARY_GAP,
            boundary_gap=error.gap,
        )

    for role_selection in realized_roles:
        for conjunct in role_selection.conjuncts:
            answer_targets.add(conjunct.selected_label)

    indexes = tuple(
        ordinal
        for ordinal, item in enumerate(inventory.constituents, 1)
        if _label_for(inventory, item) in answer_targets
    )
    return SourceGroundedSelectionResult(
        event_id=event_id,
        status=SourceGroundedSelectionStatus.SELECTED,
        answer=ConstituentSelectionAnswer(
            event_id=event_id,
            status=ConstituentSelectionStatus.SELECTED,
            selected_label_indexes=indexes,
        ),
        realized_roles=tuple(realized_roles),
    )


def role_boundary_ranges(
    selection: SourceGroundedSelectionResult, source_text: str
) -> dict[DecontextualizationRoleKind, SourceRange]:
    """Bind each realized role's complete selected boundary to Source."""
    ranges: dict[DecontextualizationRoleKind, SourceRange] = {}
    for role in selection.realized_roles:
        if role.conjuncts:
            start = min(conjunct.canonical_boundary.start for conjunct in role.conjuncts)
            end = max(conjunct.canonical_boundary.end for conjunct in role.conjuncts)
            ranges[role.role] = SourceRange(start=start, end=end, text=source_text[start:end])
    return ranges
