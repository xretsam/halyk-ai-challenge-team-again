"""P7 counterfactual evidence over frozen bound inputs."""

from __future__ import annotations

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from covenant_agent.binding.models import (
    BoundExecutionPlan,
    CandidateDispositionKind,
)
from covenant_agent.runtime.evaluator import execute_plan
from covenant_agent.runtime.models import CalculationResult, CalculationState
from covenant_agent.sources.hashing import canonical_hash

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class EvidenceResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    evidence_id: Sha256
    plan_id: Sha256
    evidence_txn_id: str | None
    flipping_txn_ids: tuple[str, ...]
    reason: str

    @model_validator(mode="after")
    def _identity_must_match(self) -> "EvidenceResult":
        expected = canonical_hash(
            {
                "schema": "evidence_result/v1",
                "plan_id": self.plan_id,
                "evidence_txn_id": self.evidence_txn_id,
                "flipping_txn_ids": self.flipping_txn_ids,
                "reason": self.reason,
            }
        )
        if self.evidence_id != expected:
            raise ValueError("evidence result ID does not match its contents")
        return self


def find_runtime_evidence(
    plan: BoundExecutionPlan,
    baseline: CalculationResult,
) -> EvidenceResult:
    if baseline.state is not CalculationState.CALCULATED:
        return _result(plan, None, (), "calculation_not_available")

    contributions: dict[str, dict[str, Decimal]] = {}
    adjusted: set[str] = set()
    for binding in plan.binding_snapshot.bindings:
        for candidate in binding.candidates:
            if (
                candidate.disposition is not CandidateDispositionKind.INCLUDED
                or candidate.contribution is None
            ):
                continue
            txn_id = next(
                (
                    reference.txn_id
                    for reference in candidate.source_refs
                    if reference.kind == "ledger_row"
                ),
                None,
            )
            if txn_id is None:
                continue
            by_query = contributions.setdefault(txn_id, {})
            by_query[binding.query.query_id] = (
                by_query.get(binding.query.query_id, Decimal(0))
                + candidate.contribution
            )
            if candidate.reason == "adjusted_transaction_contribution":
                adjusted.add(txn_id)

    bindings = {
        item.query.query_id: item for item in plan.binding_snapshot.bindings
    }
    flipping: list[str] = []
    for txn_id, query_contributions in sorted(contributions.items()):
        overrides = {
            query_id: bindings[query_id].value - contribution
            for query_id, contribution in query_contributions.items()
            if bindings[query_id].value is not None
        }
        counterfactual = execute_plan(plan, overrides=overrides)
        if (
            counterfactual.state is CalculationState.CALCULATED
            and counterfactual.applicable == baseline.applicable
            and counterfactual.compliant != baseline.compliant
        ):
            flipping.append(txn_id)

    ordered = tuple(sorted(flipping))
    if len(ordered) == 1:
        return _result(plan, ordered[0], ordered, "unique_counterfactual_flip")
    corrected = tuple(item for item in ordered if item in adjusted)
    if len(corrected) == 1:
        return _result(
            plan,
            corrected[0],
            ordered,
            "unique_authority_corrected_flip",
        )
    return _result(
        plan,
        None,
        ordered,
        "no_flip" if not ordered else "non_unique_aggregate_flip",
    )


def _result(
    plan: BoundExecutionPlan,
    evidence_txn_id: str | None,
    flipping_txn_ids: tuple[str, ...],
    reason: str,
) -> EvidenceResult:
    payload = {
        "schema": "evidence_result/v1",
        "plan_id": plan.plan_id,
        "evidence_txn_id": evidence_txn_id,
        "flipping_txn_ids": flipping_txn_ids,
        "reason": reason,
    }
    return EvidenceResult(evidence_id=canonical_hash(payload), **_without_schema(payload))


def _without_schema(payload: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in payload.items() if key != "schema"}
