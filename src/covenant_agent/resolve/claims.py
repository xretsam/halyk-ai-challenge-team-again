"""P3 source-bound claims and claim-level authority resolution."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from datetime import date
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from covenant_agent.documents.doctype import DocType, Lifecycle
from covenant_agent.documents.facts import canonical_party
from covenant_agent.facts.adapters import make_fact_snapshot, make_typed_fact_bundle
from covenant_agent.facts.models import (
    AdjustmentEvent,
    AdjustmentKind,
    FactRecord,
    TypedFactBundle,
    ValidationState,
)
from covenant_agent.resolve.authority import CatalogedDocument
from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.location import all_span_references, references_for_terms
from covenant_agent.sources.models import SourceReference

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ClaimPredicate(StrEnum):
    LEDGER_FACT = "ledger_fact"
    PARTY_MEMBERSHIP = "party_membership"
    RECLASSIFICATION = "reclassification"
    OFF_LEDGER_AMOUNT = "off_ledger_amount"
    RESOLVED_LEDGER_AMOUNT = "resolved_ledger_amount"
    FX_SETTLEMENT = "fx_settlement"
    PERIOD_REASSIGNMENT = "period_reassignment"
    ONE_OFF_ITEM = "one_off_item"
    ONE_OFF_FLOOR = "one_off_floor"


class ClaimSourceKind(StrEnum):
    LEDGER = "ledger"
    DOCUMENT = "document"


class ClaimDisposition(StrEnum):
    ACCEPTED = "accepted"
    REJECTED = "rejected"
    CONFLICTED = "conflicted"
    UNSUPPORTED = "unsupported"


class RelationKind(StrEnum):
    REFERENCES = "references"
    APPLIES_TO_ACCOUNT = "applies_to_account"
    REPORTS_PERIOD = "reports_period"


class DocumentRelation(_FrozenModel):
    relation_id: Sha256
    kind: RelationKind
    source_document_id: Sha256
    target_document_id: Sha256 | None = None
    account_id: str | None = None
    period_start: date | None = None
    period_end: date | None = None
    source_refs: tuple[SourceReference, ...]

    @model_validator(mode="after")
    def _relation_identity_must_match(self) -> "DocumentRelation":
        if not self.source_refs:
            raise ValueError("document relation must point to source spans")
        if self.kind is RelationKind.REFERENCES:
            if self.target_document_id is None:
                raise ValueError("inter-document relation requires a target")
        if self.kind is RelationKind.APPLIES_TO_ACCOUNT and not self.account_id:
            raise ValueError("account relation requires account_id")
        if self.kind is RelationKind.REPORTS_PERIOD and self.period_start is None:
            raise ValueError("reporting-period relation requires a period")
        if (self.period_start is None) != (self.period_end is None):
            raise ValueError("relation period must be complete")
        expected = canonical_hash(self.semantic_payload())
        if self.relation_id != expected:
            raise ValueError("document relation ID does not match its semantics")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "document_relation/v1",
            "kind": self.kind,
            "source_document_id": self.source_document_id,
            "target_document_id": self.target_document_id,
            "account_id": self.account_id,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "source_refs": [
                reference.model_dump(mode="python") for reference in self.source_refs
            ],
        }


class AuthorityClaim(_FrozenModel):
    claim_id: Sha256
    assertion_id: Sha256
    assertion_key: str
    value_sha256: Sha256
    predicate: ClaimPredicate
    account_id: str
    period_start: date | None = None
    period_end: date | None = None
    source_kind: ClaimSourceKind
    source_document_id: Sha256 | None = None
    document_type: DocType | None = None
    lifecycle: Lifecycle | None = None
    reference_validated: bool = False
    source_identity_validated: bool
    account_scope_validated: bool
    assertion_validation_state: ValidationState
    source_refs: tuple[SourceReference, ...]

    @model_validator(mode="after")
    def _claim_identity_must_match(self) -> "AuthorityClaim":
        if not self.source_refs:
            raise ValueError("authority claim requires source provenance")
        if (self.period_start is None) != (self.period_end is None):
            raise ValueError("claim period must be complete")
        if self.source_kind is ClaimSourceKind.LEDGER:
            if self.source_document_id or self.document_type or self.lifecycle:
                raise ValueError(
                    "ledger claim cannot carry document authority metadata"
                )
        elif self.source_document_id is None or self.document_type is None:
            raise ValueError("document claim requires document identity and type")
        expected = canonical_hash(self.semantic_payload())
        if self.claim_id != expected:
            raise ValueError("claim ID does not match its assertion and source")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "authority_claim/v1",
            "assertion_id": self.assertion_id,
            "assertion_key": self.assertion_key,
            "value_sha256": self.value_sha256,
            "predicate": self.predicate,
            "account_id": self.account_id,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "source_kind": self.source_kind,
            "source_document_id": self.source_document_id,
            "document_type": self.document_type,
            "lifecycle": self.lifecycle,
            "reference_validated": self.reference_validated,
            "source_identity_validated": self.source_identity_validated,
            "account_scope_validated": self.account_scope_validated,
            "assertion_validation_state": self.assertion_validation_state,
            "source_refs": [
                reference.model_dump(mode="python") for reference in self.source_refs
            ],
        }


class AuthorityTier(_FrozenModel):
    source_kind: ClaimSourceKind
    rank: int = Field(ge=0)
    document_type: DocType | None = None
    lifecycle: Lifecycle | None = None
    requires_reference: bool = False

    def matches(self, claim: AuthorityClaim) -> bool:
        return (
            claim.source_kind is self.source_kind
            and (
                self.document_type is None or claim.document_type is self.document_type
            )
            and (self.lifecycle is None or claim.lifecycle is self.lifecycle)
            and (not self.requires_reference or claim.reference_validated)
        )


class ClaimAuthorityRule(_FrozenModel):
    predicate: ClaimPredicate
    tiers: tuple[AuthorityTier, ...]


class ClaimAuthorityPolicy(_FrozenModel):
    version: str
    policy_sha256: Sha256
    rules: tuple[ClaimAuthorityRule, ...]

    @model_validator(mode="after")
    def _policy_identity_must_match(self) -> "ClaimAuthorityPolicy":
        predicates = [rule.predicate for rule in self.rules]
        if len(predicates) != len(set(predicates)):
            raise ValueError("claim authority policy has duplicate predicates")
        expected = canonical_hash(
            {
                "schema": "claim_authority_policy/v1",
                "version": self.version,
                "rules": [
                    rule.model_dump(mode="python")
                    for rule in sorted(
                        self.rules, key=lambda item: item.predicate.value
                    )
                ],
            }
        )
        if self.policy_sha256 != expected:
            raise ValueError("claim authority policy hash does not match its rules")
        return self

    def rule_for(self, predicate: ClaimPredicate) -> ClaimAuthorityRule | None:
        return next((rule for rule in self.rules if rule.predicate is predicate), None)


class ClaimDecision(_FrozenModel):
    decision_id: Sha256
    assertion_key: str
    disposition: ClaimDisposition
    accepted_claim_id: Sha256 | None = None
    accepted_assertion_id: Sha256 | None = None
    considered_claim_ids: tuple[Sha256, ...]
    reason: str
    source_refs: tuple[SourceReference, ...]

    @model_validator(mode="after")
    def _decision_identity_must_match(self) -> "ClaimDecision":
        accepted = self.disposition is ClaimDisposition.ACCEPTED
        if accepted != (self.accepted_claim_id is not None):
            raise ValueError("accepted decision must name exactly one claim")
        if accepted != (self.accepted_assertion_id is not None):
            raise ValueError("accepted decision must name exactly one assertion")
        expected = canonical_hash(self.semantic_payload())
        if self.decision_id != expected:
            raise ValueError("claim decision ID does not match its result")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "claim_decision/v1",
            "assertion_key": self.assertion_key,
            "disposition": self.disposition,
            "accepted_claim_id": self.accepted_claim_id,
            "accepted_assertion_id": self.accepted_assertion_id,
            "considered_claim_ids": self.considered_claim_ids,
            "reason": self.reason,
            "source_refs": [
                reference.model_dump(mode="python") for reference in self.source_refs
            ],
        }


class ClaimResolution(_FrozenModel):
    resolution_id: Sha256
    policy_sha256: Sha256
    account_id: str
    decisions: tuple[ClaimDecision, ...]

    @property
    def accepted_assertion_ids(self) -> frozenset[str]:
        return frozenset(
            decision.accepted_assertion_id
            for decision in self.decisions
            if decision.accepted_assertion_id is not None
        )

    @model_validator(mode="after")
    def _resolution_identity_must_match(self) -> "ClaimResolution":
        keys = [decision.assertion_key for decision in self.decisions]
        if len(keys) != len(set(keys)):
            raise ValueError("claim resolution has duplicate assertion keys")
        expected = canonical_hash(
            {
                "schema": "claim_resolution/v1",
                "policy_sha256": self.policy_sha256,
                "account_id": self.account_id,
                "decisions": sorted(
                    decision.decision_id for decision in self.decisions
                ),
            }
        )
        if self.resolution_id != expected:
            raise ValueError("claim resolution hash does not match its decisions")
        return self


def build_policy(
    rules: Iterable[ClaimAuthorityRule], *, version: str = "1"
) -> ClaimAuthorityPolicy:
    ordered = tuple(sorted(rules, key=lambda item: item.predicate.value))
    policy_sha256 = canonical_hash(
        {
            "schema": "claim_authority_policy/v1",
            "version": version,
            "rules": [rule.model_dump(mode="python") for rule in ordered],
        }
    )
    return ClaimAuthorityPolicy(
        version=version,
        policy_sha256=policy_sha256,
        rules=ordered,
    )


def default_claim_policy() -> ClaimAuthorityPolicy:
    return _DEFAULT_POLICY


def claims_from_bundle(
    bundle: TypedFactBundle,
    *,
    account_id: str,
    period_start: date,
    period_end: date,
    document_catalog: Mapping[str, CatalogedDocument],
    relations: Iterable[DocumentRelation] = (),
) -> tuple[AuthorityClaim, ...]:
    typed_relations = tuple(relations)
    claims: list[AuthorityClaim] = []
    for fact in bundle.fact_snapshot.facts:
        if not fact.source_refs:
            continue
        predicate = (
            ClaimPredicate.PARTY_MEMBERSHIP
            if fact.concept_id.startswith("party.")
            else ClaimPredicate.LEDGER_FACT
        )
        assertion_key = _fact_assertion_key(fact)
        value_sha256 = canonical_hash(
            {
                "concept_id": fact.concept_id,
                "value": fact.value.model_dump(mode="python") if fact.value else None,
                "presence": fact.presence,
                "dimensions": fact.dimensions.model_dump(mode="python"),
            }
        )
        claims.append(
            _make_claim(
                assertion_id=fact.fact_id,
                assertion_key=assertion_key,
                value_sha256=value_sha256,
                predicate=predicate,
                account_id=fact.dimensions.entity_id or account_id,
                period_start=(
                    period_start if predicate is ClaimPredicate.LEDGER_FACT else None
                ),
                period_end=(
                    period_end if predicate is ClaimPredicate.LEDGER_FACT else None
                ),
                source_refs=fact.source_refs,
                document_catalog=document_catalog,
                relations=typed_relations,
                assertion_validation_state=fact.validation_state,
            )
        )

    for event in bundle.adjustments:
        if not event.source_refs:
            continue
        predicate = _EVENT_PREDICATES[event.kind]
        claims.append(
            _make_claim(
                assertion_id=event.event_id,
                assertion_key=_event_assertion_key(event),
                value_sha256=_event_value_hash(event),
                predicate=predicate,
                account_id=event.account_id,
                period_start=period_start,
                period_end=period_end,
                source_refs=event.source_refs,
                document_catalog=document_catalog,
                relations=typed_relations,
                assertion_validation_state=event.validation_state,
            )
        )
    return tuple(sorted(claims, key=lambda item: item.claim_id))


def resolve_claims(
    claims: Iterable[AuthorityClaim],
    *,
    account_id: str,
    period_start: date,
    period_end: date,
    policy: ClaimAuthorityPolicy | None = None,
) -> ClaimResolution:
    selected_policy = policy or default_claim_policy()
    grouped: dict[str, list[AuthorityClaim]] = {}
    for claim in claims:
        grouped.setdefault(claim.assertion_key, []).append(claim)

    decisions: list[ClaimDecision] = []
    for assertion_key, candidates in sorted(grouped.items()):
        eligible: list[tuple[int, AuthorityClaim]] = []
        rejected_reasons: set[str] = set()
        for claim in candidates:
            if claim.account_id != account_id:
                rejected_reasons.add("foreign_scope")
                continue
            if not claim.source_identity_validated:
                rejected_reasons.add("ambiguous_source")
                continue
            if not claim.account_scope_validated:
                rejected_reasons.add("foreign_scope")
                continue
            if not _period_overlaps(claim, period_start, period_end):
                rejected_reasons.add("stale_period")
                continue
            if claim.assertion_validation_state is not ValidationState.VALIDATED:
                rejected_reasons.add(
                    f"assertion_{claim.assertion_validation_state.value}"
                )
                continue
            if claim.lifecycle in {Lifecycle.SUPERSEDED, Lifecycle.DRAFT}:
                rejected_reasons.add("stale_lifecycle")
                continue
            rule = selected_policy.rule_for(claim.predicate)
            if rule is None:
                rejected_reasons.add("unsupported_predicate")
                continue
            rank = max(
                (tier.rank for tier in rule.tiers if tier.matches(claim)),
                default=None,
            )
            if rank is None:
                rejected_reasons.add("unauthorized_source")
                continue
            eligible.append((rank, claim))

        considered = tuple(sorted(claim.claim_id for claim in candidates))
        all_refs = _unique_refs(
            reference for claim in candidates for reference in claim.source_refs
        )
        if not eligible:
            disposition = (
                ClaimDisposition.UNSUPPORTED
                if "unsupported_predicate" in rejected_reasons
                else ClaimDisposition.REJECTED
            )
            decisions.append(
                _make_decision(
                    assertion_key=assertion_key,
                    disposition=disposition,
                    considered_claim_ids=considered,
                    reason="+".join(sorted(rejected_reasons)) or "no_authorized_claim",
                    source_refs=all_refs,
                )
            )
            continue

        top_rank = max(rank for rank, _ in eligible)
        top = sorted(
            (claim for rank, claim in eligible if rank == top_rank),
            key=lambda item: item.claim_id,
        )
        if len({claim.value_sha256 for claim in top}) > 1:
            decisions.append(
                _make_decision(
                    assertion_key=assertion_key,
                    disposition=ClaimDisposition.CONFLICTED,
                    considered_claim_ids=considered,
                    reason="equal_authority_value_conflict",
                    source_refs=all_refs,
                )
            )
            continue

        accepted = top[0]
        decisions.append(
            _make_decision(
                assertion_key=assertion_key,
                disposition=ClaimDisposition.ACCEPTED,
                accepted_claim_id=accepted.claim_id,
                accepted_assertion_id=accepted.assertion_id,
                considered_claim_ids=considered,
                reason=(
                    "equivalent_claims_merged" if len(top) > 1 else "highest_authority"
                ),
                source_refs=all_refs,
            )
        )

    ordered = tuple(sorted(decisions, key=lambda item: item.assertion_key))
    resolution_id = canonical_hash(
        {
            "schema": "claim_resolution/v1",
            "policy_sha256": selected_policy.policy_sha256,
            "account_id": account_id,
            "decisions": sorted(decision.decision_id for decision in ordered),
        }
    )
    return ClaimResolution(
        resolution_id=resolution_id,
        policy_sha256=selected_policy.policy_sha256,
        account_id=account_id,
        decisions=ordered,
    )


def apply_claim_resolution(
    bundle: TypedFactBundle, resolution: ClaimResolution
) -> TypedFactBundle:
    accepted = resolution.accepted_assertion_ids
    facts = tuple(
        fact for fact in bundle.fact_snapshot.facts if fact.fact_id in accepted
    )
    events = tuple(event for event in bundle.adjustments if event.event_id in accepted)
    snapshot = make_fact_snapshot(
        source_snapshot_sha256=bundle.fact_snapshot.source_snapshot_sha256,
        registry=bundle.fact_snapshot.registry,
        facts=facts,
    )
    return make_typed_fact_bundle(snapshot, events)


def _make_claim(
    *,
    assertion_id: str,
    assertion_key: str,
    value_sha256: str,
    predicate: ClaimPredicate,
    account_id: str,
    period_start: date | None,
    period_end: date | None,
    source_refs: tuple[SourceReference, ...],
    document_catalog: Mapping[str, CatalogedDocument],
    relations: tuple[DocumentRelation, ...],
    assertion_validation_state: ValidationState,
) -> AuthorityClaim:
    document_ids = sorted(
        {
            reference.document_id
            for reference in source_refs
            if reference.kind == "document_span"
        }
    )
    ledger_ids = {
        reference.ledger_sha256
        for reference in source_refs
        if reference.kind == "ledger_row"
    }
    if document_ids:
        document_id = document_ids[0]
        document = document_catalog.get(document_id)
        source_kind = ClaimSourceKind.DOCUMENT
        source_identity_validated = len(document_ids) == 1 and not ledger_ids
        account_relations = [
            relation
            for relation in relations
            if relation.kind is RelationKind.APPLIES_TO_ACCOUNT
            and relation.source_document_id == document_id
        ]
        account_scope_validated = bool(
            document is not None
            and account_id in document.accounts
            and (
                not account_relations
                or any(
                    relation.account_id == account_id
                    for relation in account_relations
                )
            )
        )
        document_type = document.doc_type if document else DocType.OTHER
        lifecycle = document.lifecycle if document else Lifecycle.UNKNOWN
        reference_validated = any(
            relation.kind is RelationKind.REFERENCES
            and relation.target_document_id == document_id
            for relation in relations
        )
        reporting_periods = [
            relation
            for relation in relations
            if relation.kind is RelationKind.REPORTS_PERIOD
            and relation.source_document_id == document_id
            and relation.period_start is not None
            and relation.period_end is not None
        ]
        period_start = None
        period_end = None
        if (
            len(reporting_periods) == 1
            and predicate is not ClaimPredicate.PARTY_MEMBERSHIP
        ):
            period_start = reporting_periods[0].period_start
            period_end = reporting_periods[0].period_end
    else:
        document_id = None
        document_type = None
        lifecycle = None
        source_kind = ClaimSourceKind.LEDGER
        reference_validated = False
        source_identity_validated = len(ledger_ids) == 1
        account_scope_validated = True
    payload = {
        "schema": "authority_claim/v1",
        "assertion_id": assertion_id,
        "assertion_key": assertion_key,
        "value_sha256": value_sha256,
        "predicate": predicate,
        "account_id": account_id,
        "period_start": period_start,
        "period_end": period_end,
        "source_kind": source_kind,
        "source_document_id": document_id,
        "document_type": document_type,
        "lifecycle": lifecycle,
        "reference_validated": reference_validated,
        "source_identity_validated": source_identity_validated,
        "account_scope_validated": account_scope_validated,
        "assertion_validation_state": assertion_validation_state,
        "source_refs": [
            reference.model_dump(mode="python") for reference in source_refs
        ],
    }
    return AuthorityClaim(
        claim_id=canonical_hash(payload), **payload_without_schema(payload)
    )


def _make_decision(
    *,
    assertion_key: str,
    disposition: ClaimDisposition,
    considered_claim_ids: tuple[str, ...],
    reason: str,
    source_refs: tuple[SourceReference, ...],
    accepted_claim_id: str | None = None,
    accepted_assertion_id: str | None = None,
) -> ClaimDecision:
    payload = {
        "schema": "claim_decision/v1",
        "assertion_key": assertion_key,
        "disposition": disposition,
        "accepted_claim_id": accepted_claim_id,
        "accepted_assertion_id": accepted_assertion_id,
        "considered_claim_ids": considered_claim_ids,
        "reason": reason,
        "source_refs": [
            reference.model_dump(mode="python") for reference in source_refs
        ],
    }
    return ClaimDecision(
        decision_id=canonical_hash(payload),
        assertion_key=assertion_key,
        disposition=disposition,
        accepted_claim_id=accepted_claim_id,
        accepted_assertion_id=accepted_assertion_id,
        considered_claim_ids=considered_claim_ids,
        reason=reason,
        source_refs=source_refs,
    )


def make_document_relation(
    *,
    kind: RelationKind,
    source_document_id: str,
    source_refs: Iterable[SourceReference],
    target_document_id: str | None = None,
    account_id: str | None = None,
    period_start: date | None = None,
    period_end: date | None = None,
) -> DocumentRelation:
    references = _unique_refs(source_refs)
    payload = {
        "schema": "document_relation/v1",
        "kind": kind,
        "source_document_id": source_document_id,
        "target_document_id": target_document_id,
        "account_id": account_id,
        "period_start": period_start,
        "period_end": period_end,
        "source_refs": [
            reference.model_dump(mode="python") for reference in references
        ],
    }
    return DocumentRelation(
        relation_id=canonical_hash(payload), **payload_without_schema(payload)
    )


def relations_from_catalog(
    catalog: Iterable[CatalogedDocument],
) -> tuple[DocumentRelation, ...]:
    """Extract typed account, period, reference, and supersession relations."""

    documents = tuple(catalog)
    relations: list[DocumentRelation] = []
    for document in documents:
        source = document.source_document
        if source is None or not source.pages:
            continue
        for account_id in document.accounts:
            references = references_for_terms((source,), (account_id,))
            relations.append(
                make_document_relation(
                    kind=RelationKind.APPLIES_TO_ACCOUNT,
                    source_document_id=document.content_hash,
                    account_id=account_id,
                    source_refs=references or all_span_references(source),
                )
            )
        if document.reporting_year is not None:
            year = document.reporting_year
            references = references_for_terms((source,), (str(year),))
            relations.append(
                make_document_relation(
                    kind=RelationKind.REPORTS_PERIOD,
                    source_document_id=document.content_hash,
                    period_start=date(year, 1, 1),
                    period_end=date(year, 12, 31),
                    source_refs=references or all_span_references(source),
                )
            )

    notes = [
        document
        for document in documents
        if document.doc_type is DocType.FINANCIAL_STATEMENT_NOTES
        and document.lifecycle is Lifecycle.CURRENT
        and document.source_document is not None
    ]
    reports = [
        document
        for document in documents
        if document.doc_type is DocType.AGREED_UPON_PROCEDURES
    ]
    for note in notes:
        for report in reports:
            shared = sorted(set(note.audit_report_ids) & set(report.audit_report_ids))
            if not shared or note.source_document is None:
                continue
            references = references_for_terms((note.source_document,), shared)
            relations.append(
                make_document_relation(
                    kind=RelationKind.REFERENCES,
                    source_document_id=note.content_hash,
                    target_document_id=report.content_hash,
                    source_refs=references or all_span_references(note.source_document),
                )
            )

    unique = {relation.relation_id: relation for relation in relations}
    return tuple(unique[key] for key in sorted(unique))


def payload_without_schema(payload: Mapping[str, object]) -> dict[str, object]:
    return {key: value for key, value in payload.items() if key != "schema"}


def _period_overlaps(claim: AuthorityClaim, start: date, end: date) -> bool:
    if claim.period_start is None or claim.period_end is None:
        return True
    return claim.period_start <= end and start <= claim.period_end


def _unique_refs(references: Iterable[SourceReference]) -> tuple[SourceReference, ...]:
    by_id = {
        canonical_hash(reference.model_dump(mode="python")): reference
        for reference in references
    }
    return tuple(by_id[key] for key in sorted(by_id))


def _fact_assertion_key(fact: FactRecord) -> str:
    dimensions = fact.dimensions
    if fact.concept_id.startswith("party."):
        return f"{fact.concept_id}:{canonical_party(dimensions.counterparty or '')}"
    return f"{fact.concept_id}:txn:{dimensions.transaction_id or fact.fact_id}"


_EVENT_PREDICATES = {
    AdjustmentKind.RECLASSIFICATION: ClaimPredicate.RECLASSIFICATION,
    AdjustmentKind.OFF_LEDGER_AMOUNT: ClaimPredicate.OFF_LEDGER_AMOUNT,
    AdjustmentKind.RESOLVED_LEDGER_AMOUNT: ClaimPredicate.RESOLVED_LEDGER_AMOUNT,
    AdjustmentKind.FX_SETTLEMENT: ClaimPredicate.FX_SETTLEMENT,
    AdjustmentKind.PERIOD_REASSIGNMENT: ClaimPredicate.PERIOD_REASSIGNMENT,
    AdjustmentKind.ONE_OFF_ITEM: ClaimPredicate.ONE_OFF_ITEM,
    AdjustmentKind.ONE_OFF_FLOOR: ClaimPredicate.ONE_OFF_FLOOR,
}


def _event_assertion_key(event: AdjustmentEvent) -> str:
    prefix = event.kind.value
    if event.target_txn_id:
        return f"{prefix}:txn:{event.target_txn_id}"
    if event.counterparty:
        return f"{prefix}:party:{canonical_party(event.counterparty)}"
    if event.to_concept_id:
        return f"{prefix}:concept:{event.to_concept_id}"
    return f"{prefix}:account:{event.account_id}"


def _event_value_hash(event: AdjustmentEvent) -> str:
    payload = event.semantic_payload().copy()
    payload.pop("source_refs", None)
    payload.pop("account_id", None)
    return canonical_hash(payload)


_LEDGER_TIER = AuthorityTier(source_kind=ClaimSourceKind.LEDGER, rank=100)
_KYC_TIER = AuthorityTier(
    source_kind=ClaimSourceKind.DOCUMENT,
    document_type=DocType.KYC_DOSSIER,
    lifecycle=Lifecycle.CURRENT,
    rank=100,
)
_NOTES_TIER = AuthorityTier(
    source_kind=ClaimSourceKind.DOCUMENT,
    document_type=DocType.FINANCIAL_STATEMENT_NOTES,
    lifecycle=Lifecycle.CURRENT,
    rank=80,
)
_TREASURY_TIER = AuthorityTier(
    source_kind=ClaimSourceKind.DOCUMENT,
    document_type=DocType.TREASURY_MEMO,
    lifecycle=Lifecycle.CURRENT,
    rank=100,
)
_AUP_TIER = AuthorityTier(
    source_kind=ClaimSourceKind.DOCUMENT,
    document_type=DocType.AGREED_UPON_PROCEDURES,
    lifecycle=Lifecycle.FINAL,
    rank=100,
    requires_reference=True,
)

_DEFAULT_POLICY = build_policy(
    (
        ClaimAuthorityRule(
            predicate=ClaimPredicate.LEDGER_FACT,
            tiers=(_LEDGER_TIER,),
        ),
        ClaimAuthorityRule(
            predicate=ClaimPredicate.PARTY_MEMBERSHIP,
            tiers=(_KYC_TIER,),
        ),
        ClaimAuthorityRule(
            predicate=ClaimPredicate.RECLASSIFICATION,
            tiers=(_AUP_TIER, _NOTES_TIER),
        ),
        *(
            ClaimAuthorityRule(
                predicate=predicate,
                tiers=(_TREASURY_TIER, _NOTES_TIER),
            )
            for predicate in (
                ClaimPredicate.OFF_LEDGER_AMOUNT,
                ClaimPredicate.RESOLVED_LEDGER_AMOUNT,
                ClaimPredicate.FX_SETTLEMENT,
                ClaimPredicate.PERIOD_REASSIGNMENT,
            )
        ),
        ClaimAuthorityRule(
            predicate=ClaimPredicate.ONE_OFF_ITEM,
            tiers=(_NOTES_TIER,),
        ),
        ClaimAuthorityRule(
            predicate=ClaimPredicate.ONE_OFF_FLOOR,
            tiers=(_NOTES_TIER,),
        ),
    )
)
