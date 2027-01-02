"""Prior committed named Actor candidate context; not an identity classifier."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from collections.abc import Callable

from kotekomi_domain import DocumentRepresentationBundle

from kotekomi_application.context_planning import (
    PARAGRAPH_SEGMENT_V2,
    PARAGRAPH_SEGMENT_V3,
    paragraph_source_segments,
)
from kotekomi_application.document_entity_reconciliation import (
    normalize_entity_name,
    terminal_entity_name_match,
)
from kotekomi_application.hybrid_document_orchestration import (
    ValidatedHybridParagraphReceipt,
)
from kotekomi_application.hybrid_document_references import (
    LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID,
    MAX_NAMED_SOURCE_JUDGMENTS,
    NAMED_SOURCE_CONTEXT_POLICY_ID,
    LateNamedSourceScope,
    NamedSourceContextCandidate,
    NamedSourceContextPacket,
    NamedSourceContextPolicyId,
    NamedSourceContextTarget,
    QualifiedNamedRoleWitness,
    ReferenceSpan,
    build_reference_span,
    exact_earlier_named_role_segment,
)
from kotekomi_application.hybrid_mention_boundary_adjudication import (
    effective_mention_candidate_ids,
)
from kotekomi_application.hybrid_mention_interpretation import (
    ContextualKind,
    HybridExtractionPreview,
    Referentiality,
    hybrid_source_segment_id,
)
from kotekomi_application.hybrid_standing_facts import QualifiedStandingFactMember
from kotekomi_application.local_identity_projection import LocalIdentityAppend

_MAX_CANDIDATES = 4


class NamedSourceContextIndex:
    """Only postcommit current changes enter this indexed source prefix."""

    def __init__(
        self, policy_id: NamedSourceContextPolicyId = NAMED_SOURCE_CONTEXT_POLICY_ID
    ) -> None:
        self._policy_id: NamedSourceContextPolicyId = policy_id
        self._by_terminal: dict[str, list[NamedSourceContextCandidate]] = defaultdict(list)

    def prepare(
        self,
        append: LocalIdentityAppend,
        validated: ValidatedHybridParagraphReceipt,
        qualified_facts: tuple[QualifiedStandingFactMember, ...],
    ) -> tuple[NamedSourceContextCandidate, ...]:
        additions: list[NamedSourceContextCandidate] = []
        roles: dict[str, list[QualifiedNamedRoleWitness]] = defaultdict(list)
        for member in qualified_facts:
            witness = member.named_role_witness()
            subject = member.draft.subject_candidate_id
            if witness is not None and subject is not None:
                roles[subject].append(witness)
        views = {v.id: v for v in validated.bundle.text_views}
        redirects = {r.from_entity_id: r for r in append.redirects}
        for row in append.mentions:
            location = row.occurrence.evidence.location
            span = build_reference_span(
                append.representation_id,
                validated.node,
                views[location.text_view_id],
                location.start_char,
                location.end_char,
            )
            if span.text != row.occurrence.evidence.exact_text:
                raise ValueError("Named context prior occurrence differs from its source span.")
            redirect = redirects.get(row.provisional_entity_id)
            proof_ids = (
                tuple(
                    sorted(
                        item
                        for item in (
                            redirect.evidence_target_id,
                            redirect.accepted_occurrence_id,
                            redirect.authority_activity_id,
                            redirect.reference_decision_id,
                        )
                        if item is not None
                    )
                )
                if redirect is not None
                else ()
            )
            if redirect is not None and redirect.qualified_role_alias is not None:
                role = redirect.qualified_role_alias.witness
                proof_ids = tuple(
                    sorted(
                        (
                            *proof_ids,
                            role.qualification_id,
                            role.proposition_decision_id,
                            role.assertion_proposal_id,
                        )
                    )
                )
            candidate = NamedSourceContextCandidate(
                mention_id=row.mention_id,
                provisional_entity_id=row.provisional_entity_id,
                current_entity_id=row.current_entity_id,
                record_type=row.occurrence.record_type,
                authority=row.authority.value,
                authority_reference_ids=proof_ids,
                paragraph_ordinal=append.ordinal,
                span=span,
                qualified_roles=tuple(
                    sorted(roles.get(row.mention_id, ()), key=lambda role: role.draft_id)
                ),
            )
            additions.append(candidate)
        return tuple(additions)

    def apply(self, additions: tuple[NamedSourceContextCandidate, ...]) -> None:
        for candidate in additions:
            parts = normalize_entity_name(candidate.span.text).split()
            if parts:
                self._by_terminal[parts[-1]].append(candidate)

    def packet(
        self,
        preview: HybridExtractionPreview,
        preview_sha256: str,
        bundle: DocumentRepresentationBundle,
        ordinal: int,
        has_exact_authority: Callable[[ReferenceSpan], bool] | None = None,
        *,
        late_scope: LateNamedSourceScope | None = None,
        earlier_current: tuple[NamedSourceContextCandidate, ...] = (),
        late_eligible_ids: frozenset[str] = frozenset(),
    ) -> NamedSourceContextPacket | None:
        node = next(n for n in bundle.nodes if n.id == preview.paragraph_node_id)
        view = next(v for v in bundle.text_views if v.id == node.text_view_id)
        text = view.text[node.start_char : node.end_char]
        segments = {
            hybrid_source_segment_id(bundle.representation.id, node.id, seg): seg
            for seg in paragraph_source_segments(text, PARAGRAPH_SEGMENT_V2)
        }
        v3_segments = (
            paragraph_source_segments(text, PARAGRAPH_SEGMENT_V3) if late_scope is not None else ()
        )
        selected = set(
            effective_mention_candidate_ids(
                preview.boundary_decisions, preview.boundary_adjudications
            )
        )
        named = {
            item.candidate_id
            for item in preview.interpretations
            if item.referentiality is Referentiality.SPECIFIC_ENTITY
            and item.contextual_kind is ContextualKind.PERSON
        }
        targets: list[NamedSourceContextTarget] = []
        for current in preview.candidates:
            if current.id not in selected or current.id not in named:
                continue
            key = normalize_entity_name(current.text)
            if not key:
                continue
            segment = segments[current.source_segment_id]
            span = build_reference_span(
                bundle.representation.id,
                node,
                view,
                node.start_char + segment.start_char + current.start,
                node.start_char + segment.start_char + current.end,
            )
            if span.text != current.text:
                raise ValueError("Named context target differs from its exact HP1 source.")
            if late_scope is not None and current.id not in late_eligible_ids:
                continue
            current_matches = tuple(
                entry
                for entry in earlier_current
                if late_scope is not None
                and entry.paragraph_ordinal == ordinal
                and entry.span.node_id == span.node_id
                and entry.span.end_char < span.start_char
                and entry.mention_id != current.id
                and terminal_entity_name_match(key, normalize_entity_name(entry.span.text))
            )
            matches = tuple(
                sorted(
                    (
                        *(
                            entry
                            for entry in self._by_terminal.get(key.split()[-1], [])
                            if entry.paragraph_ordinal < ordinal
                            and terminal_entity_name_match(
                                key, normalize_entity_name(entry.span.text)
                            )
                        ),
                        *current_matches,
                    ),
                    key=lambda entry: (
                        entry.paragraph_ordinal,
                        entry.span.start_char,
                        entry.mention_id,
                    ),
                )
            )
            # Same-spelling evidence is not a full-name hypothesis by itself.
            if not any(normalize_entity_name(entry.span.text) != key for entry in matches):
                continue
            if has_exact_authority is not None and has_exact_authority(span):
                continue
            current_role_candidates = tuple(
                entry
                for entry in current_matches
                if entry.record_type == "Actor"
                and entry.qualified_roles
                and entry.authority in {"provisional", "contextual_named_reference"}
                and normalize_entity_name(entry.span.text) != key
            )
            if late_scope is not None and not current_role_candidates:
                continue

            digest = hashlib.sha256(
                json.dumps(
                    [entry.model_dump(mode="json") for entry in matches],
                    ensure_ascii=False,
                    sort_keys=True,
                    separators=(",", ":"),
                ).encode()
            ).hexdigest()
            qualified = tuple(
                entry
                for entry in matches
                if entry.record_type == "Actor"
                and entry.qualified_roles
                and entry.authority in {"provisional", "contextual_named_reference"}
                and normalize_entity_name(entry.span.text) != key
            )
            hold_reason: str | None = None
            if late_scope is not None:
                qualified = tuple(
                    entry
                    for entry in current_role_candidates
                    if exact_earlier_named_role_segment(
                        entry, span, segment, node, view, tuple(segments.values()), v3_segments
                    )
                    is not None
                )
                if not qualified:
                    hold_reason = "late_earlier_distinct_exact_segment_unavailable"
            status = (
                "overflow"
                if len(matches) > _MAX_CANDIDATES
                else "incompatible"
                if any(entry.record_type != "Actor" for entry in matches)
                else "ambiguous"
                if len({entry.current_entity_id for entry in matches}) != 1
                else "unique_role_candidate"
                if qualified
                else "unsupported"
            )
            selected_prior = qualified[-1].mention_id if status == "unique_role_candidate" else None
            targets.append(
                NamedSourceContextTarget(
                    mention_id=current.id,
                    span=span,
                    source_segment_id=current.source_segment_id,
                    source_text_sha256=current.source_text_sha256,
                    status=status,
                    candidate_count=len(matches),
                    candidate_digest=digest,
                    candidates=matches if len(matches) <= _MAX_CANDIDATES else (),
                    selected_prior_mention_id=selected_prior,
                    hold_reason=hold_reason,
                )
            )
        if not targets:
            return None
        if (
            self._policy_id == LEGACY_NAMED_SOURCE_CONTEXT_POLICY_ID
            and sum(target.status == "unique_role_candidate" for target in targets)
            > MAX_NAMED_SOURCE_JUDGMENTS
        ):
            targets = [
                target.model_copy(update={"status": "overflow", "selected_prior_mention_id": None})
                if target.status == "unique_role_candidate"
                else target
                for target in targets
            ]
        return NamedSourceContextPacket(
            policy_id=self._policy_id,
            hp1_preview_id=preview.id,
            hp1_preview_sha256=preview_sha256,
            paragraph_ordinal=ordinal,
            targets=tuple(targets),
            late_scope=late_scope,
        )
