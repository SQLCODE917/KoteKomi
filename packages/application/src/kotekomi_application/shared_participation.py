"""Recover both roles of an affirmative, coordinated participation clause."""

from itertools import pairwise

from pydantic import BaseModel, ConfigDict

from kotekomi_application.event_entity_connections import EventEntityLinguisticToken
from kotekomi_application.source_ranges import SourceRange
from kotekomi_application.trigger_dependencies import dependency_subtree


class SharedParticipation(BaseModel):
    """Exact role boundaries for selection and subsequent evidence checks."""

    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    subject: EventEntityLinguisticToken
    subject_range: SourceRange
    activity: EventEntityLinguisticToken
    activity_range: SourceRange


def derive_shared_participation(
    head: EventEntityLinguisticToken,
    tokens: tuple[EventEntityLinguisticToken, ...],
    children: dict[str, tuple[EventEntityLinguisticToken, ...]],
    source_text: str,
) -> SharedParticipation | None:
    """Bind the two roles together or leave the normal selection and time rules intact."""
    if (
        head.lemma.casefold() != "participate"
        or head.part_of_speech != "VERB"
        or head.dependency_relation != "conj"
    ):
        return None
    parent = next((t for t in tokens if t.token_id == head.head_token_id), None)
    if (
        parent is None
        or parent.dependency_relation != "root"
        or parent.head_token_id is not None
        or parent.part_of_speech != "VERB"
    ):
        return None

    # Require repeated "had" and a direct affirmative coordination. A modal,
    # alternative, negation or separate subject must not share these roles.
    first = children.get(parent.token_id, ())
    second = sorted(children.get(head.token_id, ()), key=lambda t: t.start)
    if [t.dependency_relation for t in second] != ["cc", "aux", "obl"]:
        return None
    join, auxiliary, activity = second
    if join.text.casefold() != "and" or auxiliary.text.casefold() != "had":
        return None
    subjects = [t for t in first if t.dependency_relation == "nsubj"]
    auxiliaries = [t for t in first if t.dependency_relation == "aux"]
    if len(subjects) != 1 or len(auxiliaries) != 1 or auxiliaries[0].text.casefold() != "had":
        return None
    subject = subjects[0]
    # An opening period description belongs to the first predicate. Other
    # introductory phrases can carry attribution or uncertainty.
    for modifier in (t for t in first if t.dependency_relation == "obl"):
        period = dependency_subtree(modifier, children)
        if (
            period[-1].end > subject.start
            or period[0].text.casefold() not in {"in", "during"}
            or modifier.lemma.casefold() not in {"administration", "term", "tenure"}
        ):
            return None
    if any(
        t != head and t.dependency_relation not in {"nsubj", "aux", "obj", "obl", "punct"}
        for t in first
    ):
        return None

    name = dependency_subtree(subject, children)
    if any(
        t.part_of_speech != "PROPN"
        or (t != subject and t.dependency_relation not in {"compound", "flat"})
        for t in name
    ):
        return None
    # "In" can also introduce a location or time. Only bind activity nouns
    # with a simple nominal phrase, including nested noun compounds.
    phrase = dependency_subtree(activity, children)
    prep = phrase[0]
    if (
        activity.part_of_speech != "NOUN"
        or activity.lemma.casefold() not in {"evaluation", "assessment", "review"}
        or prep.text.casefold() != "in"
        or prep.dependency_relation != "case"
        or prep.head_token_id != activity.token_id
        or phrase[-1] != activity
        or any(
            t.dependency_relation not in {"amod", "compound"}
            and not (t.dependency_relation == "det" and t.text.casefold() in {"a", "an", "the"})
            for t in phrase[1:-1]
        )
    ):
        return None

    sentence = dependency_subtree(parent, children)
    start = sentence.index(name[0])
    conjunction = sentence.index(join)
    if (
        any(t.sentence_id != head.sentence_id for t in sentence)
        or any(
            a.end > b.start or source_text[a.end : b.start].strip() for a, b in pairwise(sentence)
        )
        or sentence[start : start + len(name) + 2] != (*name, auxiliaries[0], parent)
        or parent.end > join.start
        or sentence[conjunction : conjunction + 3 + len(phrase)] != (join, auxiliary, head, *phrase)
        or any(t.dependency_relation != "punct" for t in sentence if t.start >= activity.end)
    ):
        return None
    return SharedParticipation(
        subject=subject,
        subject_range=SourceRange(
            start=name[0].start, end=name[-1].end, text=source_text[name[0].start : name[-1].end]
        ),
        activity=activity,
        activity_range=SourceRange(
            start=prep.start, end=activity.end, text=source_text[prep.start : activity.end]
        ),
    )
