"""Named participants of one accepted Assertion, without inferring reciprocal claims."""

from collections.abc import Mapping
from dataclasses import dataclass

from kotekomi_domain import Assertion, Event


@dataclass(frozen=True)
class AssertionParticipants:
    subject_ids: tuple[str, ...]
    recipient_id: str | None = None
    object_participant_ids: tuple[str, ...] = ()

    def matches(self, event: Event) -> bool:
        members = self.subject_ids
        if self.recipient_id is not None:
            members = (*members, self.recipient_id)
        actors = tuple(i for i in members if i.startswith("act_"))
        organizations = tuple(i for i in members if i.startswith("org_"))
        return (
            len(actors) + len(organizations) == len(members)
            and actors == event.participant_actor_ids
            and organizations == event.participant_organization_ids
        )


def _joint_subjects(assertion: Assertion) -> tuple[str, ...]:
    ids = assertion.qualifiers["subject_ids"]
    if not isinstance(assertion.subject_value, str) or not assertion.subject_value.strip():
        raise ValueError("A joint subject requires its exact wording.")
    if not isinstance(ids, list) or len(ids) < 2:
        raise ValueError("A joint subject requires multiple names.")
    members: list[str] = []
    for item in ids:
        if not isinstance(item, str) or not item.startswith(("act_", "org_")) or item in members:
            raise ValueError("A joint subject needs distinct Actor or Organization IDs.")
        members.append(item)
    return tuple(members)


def require_qualified_event_attachment(assertion: Assertion, event: Event | None) -> None:
    """One accepted graph attachment rule; never infer roles from an Event name."""
    event_id = assertion.qualified_event_id
    if event_id is not None and (
        event is None
        or event.id != event_id
        or assertion.subject_entity_id
        not in (*event.participant_actor_ids, *event.participant_organization_ids)
    ):
        raise ValueError("Qualified Assertion attachment lacks its accepted Event subject.")


def assertion_participants(
    assertion: Assertion, events: Mapping[str, Event]
) -> AssertionParticipants:
    """Expose literal participants independently; legacy reviewed groups require their Event."""
    q = assertion.qualifiers
    subject = assertion.subject_entity_id
    if "subject_ids" not in q and "recipient_id" not in q:
        recipient = next(
            (p.entity_id for p in assertion.object_participants if p.role == "recipient"), None
        )
        return AssertionParticipants(
            (subject,) if subject else (),
            recipient_id=recipient,
            object_participant_ids=tuple(
                sorted({p.entity_id for p in assertion.object_participants if p.role == "object"})
            ),
        )

    event_id = q.get("event_id")
    if not isinstance(event_id, str) or not event_id.startswith("evt_"):
        raise ValueError("Named participants require an Event reference.")
    event = events.get(event_id)
    if "subject_ids" in q:
        participants = AssertionParticipants(_joint_subjects(assertion))
        if event is None:
            # Joint Assertions can precede Event approval. Never read a pending Event.
            return AssertionParticipants(())
    else:
        recipient = q["recipient_id"]
        if not isinstance(recipient, str) or subject is None:
            raise ValueError("A recipient needs a named subject and recipient.")
        participants = AssertionParticipants((subject,), recipient)
    if event is None or not participants.matches(event):
        raise ValueError("Assertion roles disagree with the accepted Event participants.")
    return participants
