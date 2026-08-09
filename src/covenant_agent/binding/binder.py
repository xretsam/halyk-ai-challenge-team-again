"""P5 compatibility binder with explicit inclusion/exclusion completeness."""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from decimal import Decimal

from covenant_agent.binding.models import (
    BindingSnapshot,
    BindingState,
    BoundExecutionPlan,
    CandidateDisposition,
    CandidateDispositionKind,
    FactQuery,
    InputBinding,
)
from covenant_agent.calc.engine import MetricTotals, build_totals
from covenant_agent.covenants.specification import (
    CovenantSpecification,
    InputExpr,
    QueryPeriod,
    RuntimeUnit,
    expression_inputs,
)
from covenant_agent.documents.facts import party_names_match
from covenant_agent.facts.extraction import ResolvedFacts
from covenant_agent.facts.models import (
    AdjustmentEvent,
    AdjustmentKind,
    EntityScope,
    ValueType,
)
from covenant_agent.ledger.metrics import (
    Metric,
    classify_metric,
    metric_amount,
    statement_quarter,
)
from covenant_agent.resolve.claims import ClaimDisposition
from covenant_agent.sources.builders import ledger_row_reference
from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.models import LedgerObservation


def bind_specification(
    specification: CovenantSpecification,
    facts: ResolvedFacts,
    observations: Sequence[LedgerObservation],
) -> BoundExecutionPlan:
    """Freeze all inputs needed by one specification into a complete plan."""

    transactions = [item.transaction for item in observations]
    totals = build_totals(
        transactions,
        facts.accepted,
        specification.period_start.isoformat(),
        specification.period_end.isoformat(),
    )
    roots = [specification.expression]
    if specification.applicability is not None:
        roots.append(specification.applicability.expression)
    inputs: dict[str, InputExpr] = {}
    for root in roots:
        for item in expression_inputs(root, specification.definitions):
            inputs[canonical_hash(item.model_dump(mode="python"))] = item

    bindings = tuple(
        sorted(
            (
                _bind_input(item, specification, facts, observations, totals)
                for item in inputs.values()
            ),
            key=lambda item: item.query.query_id,
        )
    )
    snapshot_payload = {
        "schema": "binding_snapshot/v1",
        "source_snapshot_sha256": facts.accepted.fact_snapshot.source_snapshot_sha256,
        "fact_bundle_id": facts.accepted.bundle_id,
        "claim_resolution_id": facts.resolution.resolution_id,
        "bindings": [item.binding_id for item in bindings],
    }
    snapshot = BindingSnapshot(
        binding_snapshot_id=canonical_hash(snapshot_payload),
        source_snapshot_sha256=facts.accepted.fact_snapshot.source_snapshot_sha256,
        fact_bundle_id=facts.accepted.bundle_id,
        claim_resolution_id=facts.resolution.resolution_id,
        bindings=bindings,
    )
    plan_payload = {
        "schema": "bound_execution_plan/v1",
        "specification_id": specification.specification_id,
        "binding_snapshot_id": snapshot.binding_snapshot_id,
    }
    return BoundExecutionPlan(
        plan_id=canonical_hash(plan_payload),
        specification=specification,
        binding_snapshot=snapshot,
    )


def _bind_input(
    input_node: InputExpr,
    specification: CovenantSpecification,
    facts: ResolvedFacts,
    observations: Sequence[LedgerObservation],
    totals: MetricTotals,
) -> InputBinding:
    concept = facts.accepted.fact_snapshot.registry.get(input_node.concept_id)
    if concept is None:
        raise ValueError(f"cannot bind unregistered concept {input_node.concept_id!r}")
    unit = (
        RuntimeUnit.MONEY
        if concept.value_type is ValueType.MONEY
        else RuntimeUnit.BOOLEAN
        if concept.value_type is ValueType.BOOLEAN
        else RuntimeUnit.NUMBER
    )
    query_payload = {
        "schema": "fact_query/v1",
        "concept_id": input_node.concept_id,
        "scope": input_node.scope,
        "query_period": input_node.period,
        "period_start": specification.period_start,
        "period_end": specification.period_end,
        "aggregation": concept.aggregation,
        "unit": unit,
        "currency": "USD" if unit is RuntimeUnit.MONEY else None,
    }
    query = FactQuery(query_id=canonical_hash(query_payload), **_without_schema(query_payload))

    value, contribution_rows = _query_value(input_node, totals)
    candidates = _candidate_dispositions(
        input_node,
        specification,
        facts,
        observations,
        contribution_rows,
        totals.adjusted_txn_ids,
    )
    relevant_decisions = _relevant_decisions(input_node, facts, observations)
    state = _binding_state(candidates, relevant_decisions)
    included_ids = _included_assertions(input_node, facts, contribution_rows)
    excluded_ids = tuple(
        sorted(
            {
                claim.assertion_id
                for decision in relevant_decisions
                if decision.disposition is not ClaimDisposition.ACCEPTED
                for claim in facts.claims
                if claim.claim_id in decision.considered_claim_ids
            }
        )
    )
    point_value = value if state is BindingState.BOUND else None
    possible_min = value if state is BindingState.BOUND else Decimal(0)
    possible_max = value if state is BindingState.BOUND else None
    binding_payload = {
        "schema": "input_binding/v1",
        "query": query.model_dump(mode="python"),
        "state": state,
        "value": point_value,
        "included_assertion_ids": included_ids,
        "excluded_assertion_ids": excluded_ids,
        "authority_decision_ids": tuple(
            sorted(item.decision_id for item in relevant_decisions)
        ),
        "candidates": [item.model_dump(mode="python") for item in candidates],
        "possible_min": possible_min,
        "possible_max": possible_max,
    }
    return InputBinding(
        binding_id=canonical_hash(binding_payload),
        query=query,
        state=state,
        value=point_value,
        included_assertion_ids=included_ids,
        excluded_assertion_ids=excluded_ids,
        authority_decision_ids=tuple(
            sorted(item.decision_id for item in relevant_decisions)
        ),
        candidates=candidates,
        possible_min=possible_min,
        possible_max=possible_max,
    )


def _query_value(
    input_node: InputExpr,
    totals: MetricTotals,
) -> tuple[Decimal, tuple[tuple[str, Decimal], ...]]:
    if input_node.concept_id == "covenant.one_off_addbacks":
        return totals.one_off_addbacks, ()
    metric = Metric(input_node.concept_id)
    contributions = [
        item
        for item in totals.contributions
        if item.metric is metric
        and item.scope.value == input_node.scope.value
        and (
            input_node.period is not QueryPeriod.FOURTH_QUARTER
            or item.quarter == 4
        )
    ]
    value = sum((item.amount for item in contributions), start=Decimal(0))
    if (
        input_node.scope is EntityScope.BORROWER
        and input_node.period is not QueryPeriod.FOURTH_QUARTER
    ):
        value += totals.off_ledger.get(metric, Decimal(0))
    return value, tuple((item.txn_id, item.amount) for item in contributions)


def _candidate_dispositions(
    input_node: InputExpr,
    specification: CovenantSpecification,
    facts: ResolvedFacts,
    observations: Sequence[LedgerObservation],
    contribution_rows: tuple[tuple[str, Decimal], ...],
    adjusted_txn_ids: set[str],
) -> tuple[CandidateDisposition, ...]:
    contributions: dict[str, Decimal] = {}
    for txn_id, amount in contribution_rows:
        contributions[txn_id] = contributions.get(txn_id, Decimal(0)) + amount

    transaction_id_counts = Counter(
        item.transaction.txn_id for item in observations
    )
    candidates: list[CandidateDisposition] = []
    for observation in observations:
        transaction = observation.transaction
        refs = (ledger_row_reference(observation),)
        if transaction.txn_id in contributions:
            if transaction_id_counts[transaction.txn_id] > 1:
                candidates.append(
                    CandidateDisposition(
                        candidate_id=observation.observation_id,
                        disposition=CandidateDispositionKind.UNRESOLVED,
                        reason="non_unique_transaction_id",
                        source_refs=refs,
                    )
                )
                continue
            if transaction.currency != "USD" and not _has_fx_authority(
                transaction.counterparty,
                transaction.currency,
                facts.accepted.adjustments,
            ):
                candidates.append(
                    CandidateDisposition(
                        candidate_id=observation.observation_id,
                        disposition=CandidateDispositionKind.UNRESOLVED,
                        reason="missing_explicit_fx_conversion",
                        source_refs=refs,
                    )
                )
                continue
            candidates.append(
                CandidateDisposition(
                    candidate_id=observation.observation_id,
                    disposition=CandidateDispositionKind.INCLUDED,
                    reason=(
                        "adjusted_transaction_contribution"
                        if transaction.txn_id in adjusted_txn_ids
                        else "contributes_to_bound_input"
                    ),
                    contribution=contributions[transaction.txn_id],
                    possible_min=contributions[transaction.txn_id],
                    possible_max=contributions[transaction.txn_id],
                    source_refs=refs,
                )
            )
            continue
        if not (
            specification.period_start.isoformat()
            <= transaction.date
            <= specification.period_end.isoformat()
        ):
            reason = "outside_query_period"
            disposition = CandidateDispositionKind.EXCLUDED
        else:
            matched = classify_metric(transaction.description)
            wrong_quarter = (
                input_node.period is QueryPeriod.FOURTH_QUARTER
                and statement_quarter(transaction.description) != 4
            )
            wrong_group_scope = (
                input_node.scope is EntityScope.GROUP
                and transaction.txn_id not in contributions
            )
            if (
                matched is not None
                and matched.value == input_node.concept_id
                and not wrong_quarter
                and not wrong_group_scope
            ):
                exclusion = _accepted_adjustment_exclusion(
                    transaction.txn_id,
                    input_node.concept_id,
                    facts.accepted.adjustments,
                )
                if exclusion is not None:
                    reason = exclusion
                    disposition = CandidateDispositionKind.EXCLUDED
                elif transaction.amount is None:
                    reason = "matching_row_has_unresolved_amount"
                    disposition = CandidateDispositionKind.UNRESOLVED
                elif metric_amount(matched, transaction.amount) is None:
                    reason = "sign_incompatible_with_concept"
                    disposition = CandidateDispositionKind.EXCLUDED
                else:
                    reason = "matching_assertion_not_accepted"
                    disposition = CandidateDispositionKind.UNRESOLVED
            elif wrong_quarter:
                reason = "outside_requested_quarter"
                disposition = CandidateDispositionKind.EXCLUDED
            elif wrong_group_scope:
                reason = "outside_requested_entity_scope"
                disposition = CandidateDispositionKind.EXCLUDED
            else:
                reason = "concept_or_scope_not_matched"
                disposition = CandidateDispositionKind.EXCLUDED
        candidates.append(
            CandidateDisposition(
                candidate_id=observation.observation_id,
                disposition=disposition,
                reason=reason,
                source_refs=refs,
            )
        )

    for event in facts.accepted.adjustments:
        contribution = _event_contribution(event, input_node, facts.accepted.adjustments)
        if contribution is None and not _event_excludes_input(event, input_node.concept_id):
            continue
        if contribution is None:
            candidates.append(
                CandidateDisposition(
                    candidate_id=event.event_id,
                    disposition=CandidateDispositionKind.EXCLUDED,
                    reason="accepted_adjustment_excludes_candidate",
                    source_refs=event.source_refs,
                )
            )
            continue
        candidates.append(
            CandidateDisposition(
                candidate_id=event.event_id,
                disposition=CandidateDispositionKind.INCLUDED,
                reason="accepted_adjustment",
                contribution=contribution,
                possible_min=contribution,
                possible_max=contribution,
                source_refs=event.source_refs,
            )
        )
    return tuple(sorted(candidates, key=lambda item: item.candidate_id))


def _event_contribution(
    event: AdjustmentEvent,
    input_node: InputExpr,
    accepted_events: Sequence[AdjustmentEvent],
) -> Decimal | None:
    if (
        event.kind is AdjustmentKind.OFF_LEDGER_AMOUNT
        and event.to_concept_id == input_node.concept_id
    ):
        return event.amount
    if (
        event.kind is AdjustmentKind.ONE_OFF_ITEM
        and input_node.concept_id == "covenant.one_off_addbacks"
        and event.amount is not None
    ):
        floors = [
            item.amount
            for item in accepted_events
            if item.kind is AdjustmentKind.ONE_OFF_FLOOR and item.amount is not None
        ]
        if floors and event.amount >= max(floors):
            return event.amount
    return None


def _accepted_adjustment_exclusion(
    txn_id: str,
    concept_id: str,
    events: Sequence[AdjustmentEvent],
) -> str | None:
    for event in events:
        if event.target_txn_id != txn_id:
            continue
        if event.kind is AdjustmentKind.PERIOD_REASSIGNMENT:
            return "accepted_period_reassignment"
        if (
            event.kind is AdjustmentKind.RECLASSIFICATION
            and event.to_concept_id != concept_id
        ):
            return "accepted_reclassification_to_other_concept"
    return None


def _event_excludes_input(event: AdjustmentEvent, concept_id: str) -> bool:
    return event.kind is AdjustmentKind.PERIOD_REASSIGNMENT or (
        event.kind is AdjustmentKind.RECLASSIFICATION
        and event.from_concept_id == concept_id
        and event.to_concept_id != concept_id
    )


def _has_fx_authority(
    counterparty: str,
    currency: str,
    events: Sequence[AdjustmentEvent],
) -> bool:
    return any(
        event.kind is AdjustmentKind.FX_SETTLEMENT
        and event.foreign_currency == currency
        and party_names_match(event.counterparty or "", counterparty)
        for event in events
    )


def _binding_state(candidates, decisions) -> BindingState:
    dispositions = {item.disposition for item in decisions}
    if ClaimDisposition.CONFLICTED in dispositions:
        return BindingState.CONFLICTED
    if ClaimDisposition.UNSUPPORTED in dispositions:
        return BindingState.UNSUPPORTED
    if any("unsupported" in item.reason for item in decisions):
        return BindingState.UNSUPPORTED
    if any(
        item.disposition is ClaimDisposition.REJECTED
        and "ambiguous" in item.reason
        for item in decisions
    ):
        return BindingState.AMBIGUOUS
    if any(
        item.disposition is CandidateDispositionKind.UNRESOLVED
        for item in candidates
    ):
        return BindingState.MISSING
    return BindingState.BOUND


def _relevant_decisions(
    input_node: InputExpr,
    facts: ResolvedFacts,
    observations: Sequence[LedgerObservation],
):
    assertion_concepts = _assertion_concepts(facts, observations)
    relevant = []
    claims_by_id = {claim.claim_id: claim for claim in facts.claims}
    for decision in facts.resolution.decisions:
        claim_concepts = {
            concept
            for claim_id in decision.considered_claim_ids
            if claim_id in claims_by_id
            for concept in assertion_concepts.get(
                claims_by_id[claim_id].assertion_id,
                (),
            )
        }
        if input_node.concept_id in claim_concepts:
            relevant.append(decision)
    return tuple(relevant)


def _assertion_concepts(
    facts: ResolvedFacts,
    observations: Sequence[LedgerObservation],
) -> dict[str, set[str]]:
    result: dict[str, set[str]] = {}
    for fact in facts.proposed.fact_snapshot.facts:
        result[fact.fact_id] = {fact.concept_id}
    observations_by_txn = {
        item.transaction.txn_id: item.transaction for item in observations
    }
    for event in facts.proposed.adjustments:
        concepts = {
            item
            for item in (event.from_concept_id, event.to_concept_id)
            if item is not None
        }
        if event.target_txn_id and event.target_txn_id in observations_by_txn:
            metric = classify_metric(
                observations_by_txn[event.target_txn_id].description
            )
            if metric is not None:
                concepts.add(metric.value)
        if event.kind in {AdjustmentKind.ONE_OFF_ITEM, AdjustmentKind.ONE_OFF_FLOOR}:
            concepts.add("covenant.one_off_addbacks")
        if event.kind is AdjustmentKind.FX_SETTLEMENT:
            concepts.update(metric.value for metric in Metric)
        result[event.event_id] = concepts
    return result


def _included_assertions(
    input_node: InputExpr,
    facts: ResolvedFacts,
    contribution_rows: tuple[tuple[str, Decimal], ...],
) -> tuple[str, ...]:
    txn_ids = {txn_id for txn_id, _ in contribution_rows}
    included = {
        fact.fact_id
        for fact in facts.accepted.fact_snapshot.facts
        if (
            fact.concept_id == input_node.concept_id
            and (
                fact.dimensions.transaction_id is None
                or fact.dimensions.transaction_id in txn_ids
            )
        )
    }
    for event in facts.accepted.adjustments:
        if _event_contribution(event, input_node, facts.accepted.adjustments) is not None:
            included.add(event.event_id)
        elif event.target_txn_id in txn_ids:
            included.add(event.event_id)
    if input_node.concept_id == "related_party_payments":
        included.update(
            fact.fact_id
            for fact in facts.accepted.fact_snapshot.facts
            if fact.concept_id == "party.related"
        )
    if input_node.concept_id == "subsidiary_asset_transfers":
        included.update(
            fact.fact_id
            for fact in facts.accepted.fact_snapshot.facts
            if fact.concept_id == "party.unrestricted_subsidiary"
        )
    return tuple(sorted(included))


def _without_schema(payload: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in payload.items() if key != "schema"}
