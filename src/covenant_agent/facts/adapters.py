"""Compatibility adapters between P2 facts and the public-baseline engine."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from datetime import date
from decimal import Decimal

from covenant_agent.documents.facts import (
    DocumentFacts,
    FxSettlement,
    OffLedgerAmount,
    OneOffItem,
    PeriodReassignment,
    Reclassification,
    ResolvedAmount,
)
from covenant_agent.facts.models import (
    AdjustmentEvent,
    AdjustmentKind,
    BooleanValue,
    ConceptRegistry,
    EntityScope,
    FactDimensions,
    FactPresence,
    FactRecord,
    FactSnapshot,
    MoneyValue,
    TypedFactBundle,
    TypedValue,
    ValidationState,
    adjustment_event_payload,
)
from covenant_agent.facts.registry import default_registry
from covenant_agent.ledger.metrics import Metric, classify_metric, metric_amount
from covenant_agent.sources.builders import ledger_row_reference
from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.location import all_span_references, references_for_terms
from covenant_agent.sources.models import (
    DocumentSource,
    LedgerObservation,
    SourceReference,
)


def _unique_refs(references: Iterable[SourceReference]) -> tuple[SourceReference, ...]:
    by_id = {
        canonical_hash(reference.model_dump(mode="python")): reference
        for reference in references
    }
    return tuple(by_id[key] for key in sorted(by_id))


def _amount_terms(amount: Decimal) -> tuple[str, ...]:
    fixed = format(amount, "f")
    normalized = fixed.rstrip("0").rstrip(".") if "." in fixed else fixed
    return tuple(
        dict.fromkeys(
            (
                fixed,
                normalized,
                f"{amount:,.2f}",
                f"${amount:,.2f}",
            )
        )
    )


def _document_refs(
    sources: Mapping[str, DocumentSource],
    source_hash: str | None,
    terms: Iterable[str],
) -> tuple[SourceReference, ...]:
    documents = (
        (sources[source_hash],)
        if source_hash is not None and source_hash in sources
        else tuple(sources.values())
    )
    references = references_for_terms(documents, terms)
    if references:
        return references
    # A legacy extractor may not retain a sufficiently unique anchor. Keep
    # the complete source-page set instead of inventing a page number.
    return _unique_refs(
        reference
        for document in documents
        for reference in all_span_references(document)
    )


def make_fact_record(
    *,
    concept_id: str,
    value: TypedValue | None,
    presence: FactPresence,
    dimensions: FactDimensions,
    source_refs: Iterable[SourceReference],
    validation_state: ValidationState,
    extractor: str,
) -> FactRecord:
    references = _unique_refs(source_refs)
    payload = {
        "schema": "typed_fact/v1",
        "concept_id": concept_id,
        "value": value.model_dump(mode="python") if value else None,
        "presence": presence,
        "dimensions": dimensions.model_dump(mode="python"),
        "source_refs": [
            reference.model_dump(mode="python") for reference in references
        ],
        "validation_state": validation_state,
        "extractor": extractor,
    }
    return FactRecord(
        fact_id=canonical_hash(payload),
        concept_id=concept_id,
        value=value,
        presence=presence,
        dimensions=dimensions,
        source_refs=references,
        validation_state=validation_state,
        extractor=extractor,
    )


def make_fact_snapshot(
    *,
    source_snapshot_sha256: str,
    facts: Iterable[FactRecord],
    registry: ConceptRegistry | None = None,
) -> FactSnapshot:
    selected_registry = registry or default_registry()
    unique = {fact.fact_id: fact for fact in facts}
    ordered = tuple(unique[key] for key in sorted(unique))
    snapshot_id = canonical_hash(
        {
            "schema": "fact_snapshot/v1",
            "source_snapshot_sha256": source_snapshot_sha256,
            "registry_sha256": selected_registry.registry_sha256,
            "facts": sorted(unique),
        }
    )
    return FactSnapshot(
        snapshot_id=snapshot_id,
        source_snapshot_sha256=source_snapshot_sha256,
        registry=selected_registry,
        facts=ordered,
    )


def make_adjustment_event(
    *,
    kind: AdjustmentKind,
    account_id: str,
    source_refs: Iterable[SourceReference],
    validation_state: ValidationState | None = None,
    target_txn_id: str | None = None,
    counterparty: str | None = None,
    amount: Decimal | None = None,
    currency: str | None = None,
    is_outflow: bool | None = None,
    from_concept_id: str | None = None,
    to_concept_id: str | None = None,
    foreign_amount: Decimal | None = None,
    foreign_currency: str | None = None,
    usd_amount: Decimal | None = None,
    service_period_start: date | None = None,
    service_period_end: date | None = None,
) -> AdjustmentEvent:
    references = _unique_refs(source_refs)
    state = validation_state or (
        ValidationState.VALIDATED if references else ValidationState.PROVISIONAL
    )
    payload = adjustment_event_payload(
        kind=kind,
        account_id=account_id,
        source_refs=references,
        validation_state=state,
        target_txn_id=target_txn_id,
        counterparty=counterparty,
        amount=amount,
        currency=currency,
        is_outflow=is_outflow,
        from_concept_id=from_concept_id,
        to_concept_id=to_concept_id,
        foreign_amount=foreign_amount,
        foreign_currency=foreign_currency,
        usd_amount=usd_amount,
        service_period_start=service_period_start,
        service_period_end=service_period_end,
    )
    return AdjustmentEvent(
        event_id=canonical_hash(payload),
        kind=kind,
        account_id=account_id,
        source_refs=references,
        validation_state=state,
        target_txn_id=target_txn_id,
        counterparty=counterparty,
        amount=amount,
        currency=currency,
        is_outflow=is_outflow,
        from_concept_id=from_concept_id,
        to_concept_id=to_concept_id,
        foreign_amount=foreign_amount,
        foreign_currency=foreign_currency,
        usd_amount=usd_amount,
        service_period_start=service_period_start,
        service_period_end=service_period_end,
    )


def make_typed_fact_bundle(
    fact_snapshot: FactSnapshot,
    adjustments: Iterable[AdjustmentEvent],
) -> TypedFactBundle:
    unique = {event.event_id: event for event in adjustments}
    ordered = tuple(unique[key] for key in sorted(unique))
    bundle_id = canonical_hash(
        {
            "schema": "typed_fact_bundle/v1",
            "fact_snapshot": fact_snapshot.snapshot_id,
            "adjustments": sorted(unique),
        }
    )
    return TypedFactBundle(
        bundle_id=bundle_id,
        fact_snapshot=fact_snapshot,
        adjustments=ordered,
    )


def combine_typed_fact_bundles(
    bundles: Iterable[TypedFactBundle],
) -> TypedFactBundle:
    items = tuple(bundles)
    if not items:
        raise ValueError("at least one typed fact bundle is required")
    source_hashes = {item.fact_snapshot.source_snapshot_sha256 for item in items}
    registries = {item.fact_snapshot.registry.registry_sha256 for item in items}
    if len(source_hashes) != 1 or len(registries) != 1:
        raise ValueError("cannot combine bundles from different sources or registries")
    snapshot = make_fact_snapshot(
        source_snapshot_sha256=items[0].fact_snapshot.source_snapshot_sha256,
        registry=items[0].fact_snapshot.registry,
        facts=(fact for item in items for fact in item.fact_snapshot.facts),
    )
    return make_typed_fact_bundle(
        snapshot,
        (event for item in items for event in item.adjustments),
    )


def adapt_legacy_facts(
    *,
    legacy: DocumentFacts,
    document_sources: Mapping[str, DocumentSource],
    observations: Sequence[LedgerObservation],
    account_id: str,
    scenario_id: str,
    period_start: date,
    period_end: date,
    source_snapshot_sha256: str,
    registry: ConceptRegistry | None = None,
) -> TypedFactBundle:
    """Convert legacy public-baseline inputs through the P2 typed boundary."""

    facts: list[FactRecord] = []
    adjustments: list[AdjustmentEvent] = []

    dimensions = FactDimensions(
        entity_id=account_id,
        scenario_id=scenario_id,
        period_start=period_start,
        period_end=period_end,
    )
    for observation in observations:
        transaction = observation.transaction
        if transaction.account_id != account_id or not (
            period_start.isoformat() <= transaction.date <= period_end.isoformat()
        ):
            continue
        if transaction.amount is None:
            continue
        metric = classify_metric(transaction.description)
        if metric is None:
            continue
        value = metric_amount(metric, transaction.amount)
        if value is None:
            continue
        facts.append(
            make_fact_record(
                concept_id=metric.value,
                value=MoneyValue(amount=value, currency=transaction.currency),
                presence=(
                    FactPresence.VERIFIED_ZERO if value == 0 else FactPresence.OBSERVED
                ),
                dimensions=dimensions.model_copy(
                    update={"transaction_id": transaction.txn_id}
                ),
                source_refs=(ledger_row_reference(observation),),
                validation_state=ValidationState.VALIDATED,
                extractor="ledger_metric_adapter/v1",
            )
        )

    for item in legacy.reclassifications:
        refs = _document_refs(
            document_sources,
            item.source_document,
            tuple(
                value for value in (item.txn_id, item.counterparty) if value is not None
            )
            + _amount_terms(item.amount),
        )
        adjustments.append(
            make_adjustment_event(
                kind=AdjustmentKind.RECLASSIFICATION,
                account_id=account_id,
                source_refs=refs,
                validation_state=(
                    ValidationState.VALIDATED
                    if refs and item.to_metric is not None
                    else ValidationState.UNSUPPORTED
                ),
                target_txn_id=item.txn_id,
                counterparty=item.counterparty,
                amount=item.amount,
                currency="USD",
                from_concept_id=item.from_metric.value if item.from_metric else None,
                to_concept_id=item.to_metric.value if item.to_metric else None,
            )
        )

    for item in legacy.off_ledger:
        refs = _document_refs(
            document_sources,
            item.source_document,
            _amount_terms(item.amount),
        )
        adjustments.append(
            make_adjustment_event(
                kind=AdjustmentKind.OFF_LEDGER_AMOUNT,
                account_id=account_id,
                source_refs=refs,
                amount=item.amount,
                currency="USD",
                to_concept_id=item.metric.value,
            )
        )

    for item in legacy.resolved_amounts:
        refs = _document_refs(
            document_sources,
            item.source_document,
            (item.txn_id, *_amount_terms(item.amount)),
        )
        adjustments.append(
            make_adjustment_event(
                kind=AdjustmentKind.RESOLVED_LEDGER_AMOUNT,
                account_id=account_id,
                source_refs=refs,
                target_txn_id=item.txn_id,
                amount=item.amount,
                currency="USD",
                is_outflow=item.is_outflow,
            )
        )

    for item in legacy.fx_settlements:
        refs = _document_refs(
            document_sources,
            item.source_document,
            (
                item.counterparty,
                item.foreign_currency,
                *_amount_terms(item.foreign_amount),
                *_amount_terms(item.usd_amount),
            ),
        )
        adjustments.append(
            make_adjustment_event(
                kind=AdjustmentKind.FX_SETTLEMENT,
                account_id=account_id,
                source_refs=refs,
                counterparty=item.counterparty,
                foreign_amount=item.foreign_amount,
                foreign_currency=item.foreign_currency,
                usd_amount=item.usd_amount,
            )
        )

    for item in legacy.period_reassignments:
        refs = _document_refs(
            document_sources,
            item.source_document,
            (item.txn_id, item.service_period_start, item.service_period_end),
        )
        adjustments.append(
            make_adjustment_event(
                kind=AdjustmentKind.PERIOD_REASSIGNMENT,
                account_id=account_id,
                source_refs=refs,
                target_txn_id=item.txn_id,
                service_period_start=(
                    date.fromisoformat(item.service_period_start)
                    if item.service_period_start
                    else None
                ),
                service_period_end=(
                    date.fromisoformat(item.service_period_end)
                    if item.service_period_end
                    else None
                ),
            )
        )

    for item in legacy.one_off_items:
        refs = _document_refs(
            document_sources,
            item.source_document,
            (item.counterparty, *_amount_terms(item.amount)),
        )
        adjustments.append(
            make_adjustment_event(
                kind=AdjustmentKind.ONE_OFF_ITEM,
                account_id=account_id,
                source_refs=refs,
                counterparty=item.counterparty,
                amount=item.amount,
                currency="USD",
            )
        )

    if legacy.one_off_floor is not None:
        refs = _document_refs(
            document_sources,
            None,
            _amount_terms(legacy.one_off_floor),
        )
        adjustments.append(
            make_adjustment_event(
                kind=AdjustmentKind.ONE_OFF_FLOOR,
                account_id=account_id,
                source_refs=refs,
                amount=legacy.one_off_floor,
                currency="USD",
            )
        )

    for party, concept_id in (
        *(
            (party, "party.related")
            for party in legacy.related_parties
        ),
        *(
            (
                party,
                "party.unrestricted_subsidiary",
            )
            for party in legacy.unrestricted_subsidiaries
        ),
    ):
        refs = _document_refs(document_sources, None, (party,))
        state = ValidationState.VALIDATED if refs else ValidationState.PROVISIONAL
        facts.append(
            make_fact_record(
                concept_id=concept_id,
                value=BooleanValue(value=True),
                presence=FactPresence.OBSERVED,
                dimensions=FactDimensions(
                    entity_id=account_id,
                    scenario_id=scenario_id,
                    counterparty=party,
                ),
                source_refs=refs,
                validation_state=state,
                extractor="document_party_adapter/v1",
            )
        )

    snapshot = make_fact_snapshot(
        source_snapshot_sha256=source_snapshot_sha256,
        facts=facts,
        registry=registry,
    )
    return make_typed_fact_bundle(snapshot, adjustments)


def legacy_facts_from_bundle(bundle: TypedFactBundle) -> DocumentFacts:
    """Deterministic compatibility view consumed by the current evaluator."""

    legacy = DocumentFacts()
    for fact in bundle.fact_snapshot.facts:
        if (
            fact.validation_state is not ValidationState.VALIDATED
            or not isinstance(fact.value, BooleanValue)
            or not fact.value.value
        ):
            continue
        party = _required(fact.dimensions.counterparty)
        if fact.concept_id == "party.related":
            legacy.related_parties.append(party)
        elif fact.concept_id == "party.unrestricted_subsidiary":
            legacy.unrestricted_subsidiaries.append(party)

    for event in bundle.adjustments:
        if event.validation_state is not ValidationState.VALIDATED:
            continue
        source = _source_document_hash(event.source_refs)
        if event.kind is AdjustmentKind.RECLASSIFICATION:
            legacy.reclassifications.append(
                Reclassification(
                    amount=_required(event.amount),
                    counterparty=event.counterparty,
                    txn_id=event.target_txn_id,
                    from_metric=(
                        Metric(event.from_concept_id) if event.from_concept_id else None
                    ),
                    to_metric=Metric(_required(event.to_concept_id)),
                    source_document=source,
                )
            )
        elif event.kind is AdjustmentKind.OFF_LEDGER_AMOUNT:
            legacy.off_ledger.append(
                OffLedgerAmount(
                    amount=_required(event.amount),
                    metric=Metric(_required(event.to_concept_id)),
                    source_document=source,
                )
            )
        elif event.kind is AdjustmentKind.RESOLVED_LEDGER_AMOUNT:
            legacy.resolved_amounts.append(
                ResolvedAmount(
                    txn_id=_required(event.target_txn_id),
                    amount=_required(event.amount),
                    is_outflow=_required(event.is_outflow),
                    source_document=source,
                )
            )
        elif event.kind is AdjustmentKind.FX_SETTLEMENT:
            legacy.fx_settlements.append(
                FxSettlement(
                    counterparty=_required(event.counterparty),
                    foreign_amount=_required(event.foreign_amount),
                    foreign_currency=_required(event.foreign_currency),
                    usd_amount=_required(event.usd_amount),
                    source_document=source,
                )
            )
        elif event.kind is AdjustmentKind.PERIOD_REASSIGNMENT:
            legacy.period_reassignments.append(
                PeriodReassignment(
                    txn_id=_required(event.target_txn_id),
                    service_period_start=(
                        event.service_period_start.isoformat()
                        if event.service_period_start
                        else ""
                    ),
                    service_period_end=(
                        event.service_period_end.isoformat()
                        if event.service_period_end
                        else ""
                    ),
                    source_document=source,
                )
            )
        elif event.kind is AdjustmentKind.ONE_OFF_ITEM:
            legacy.one_off_items.append(
                OneOffItem(
                    counterparty=_required(event.counterparty),
                    amount=_required(event.amount),
                    source_document=source,
                )
            )
        elif event.kind is AdjustmentKind.ONE_OFF_FLOOR:
            legacy.one_off_floor = _required(event.amount)
    return legacy


def _source_document_hash(references: Sequence[SourceReference]) -> str:
    for reference in references:
        if reference.kind == "document_span":
            return reference.document_id
    raise ValueError("document adjustment has no document source reference")


def _required(value):
    if value is None:
        raise ValueError("validated adjustment is missing a required value")
    return value
