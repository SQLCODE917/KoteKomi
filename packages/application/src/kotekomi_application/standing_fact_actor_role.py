"""Conservative standalone Actor title publication eligibility over exact geometry."""

from kotekomi_application.actor_title_geometry import (
    ActorRoleTitle,
    actor_title_geometry,
)
from kotekomi_application.actor_title_geometry import (
    ActorRoleTitleForm as ActorRoleTitleForm,
)
from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import direct_dependents
from kotekomi_application.trigger_scope_split import REPORTING_PREDICATE_LEMMAS


def actor_role_title(
    source: str, tokens: tuple[EventEntityLinguisticToken, ...], focus: SourceRange
) -> ActorRoleTitle | None:
    """Retain the established title assertion scope; geometry can serve other consumers."""
    geometry = actor_title_geometry(source, tokens, focus)
    if geometry is None or geometry.additive_nominal:
        return None
    root = geometry.root
    if root.lemma.casefold() in REPORTING_PREDICATE_LEMMAS or any(
        t.dependency_relation not in {"nsubj", "obj", "punct", "aux", "advmod", "obl"}
        or (t.dependency_relation == "aux" and t.lemma.casefold() != "have")
        or (
            t.dependency_relation == "advmod"
            and t.lemma.casefold() in {"not", "never", "allegedly", "reportedly"}
        )
        for t in direct_dependents(root, tokens)
    ):
        return None
    return geometry.title
