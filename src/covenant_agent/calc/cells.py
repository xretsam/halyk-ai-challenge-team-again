"""Calculation-facing cell result assembled from P4-P7 artifacts."""

from __future__ import annotations

from dataclasses import dataclass, field
from decimal import Decimal

from covenant_agent.binding.models import BoundExecutionPlan
from covenant_agent.evidence.runtime import EvidenceResult
from covenant_agent.runtime.models import CalculationResult, CalculationState
from covenant_agent.verify.runtime import VerificationResult


@dataclass
class CellResult:
    scenario_id: str
    clause: str
    status: str
    actual: Decimal
    evidence_txn_id: str | None
    resolved: bool
    notes: list[str] = field(default_factory=list)
    state: CalculationState = CalculationState.CALCULATED
    specification_id: str | None = None
    plan_id: str | None = None
    binding_snapshot_id: str | None = None
    calculation_id: str | None = None
    verification_id: str | None = None
    issues: list[str] = field(default_factory=list)
    raw: Decimal | None = None
    applicable: bool | None = None
    evidence_reason: str | None = None
    verification_passed: bool | None = None
    binding_states: dict[str, str] = field(default_factory=dict)
    binding_details: list[dict] = field(default_factory=list)
    execution_trace: list[dict] = field(default_factory=list)
    verification_checks: list[dict] = field(default_factory=list)
    evidence_flipping_txn_ids: list[str] = field(default_factory=list)
    status_stable: bool = False
    possible_actual_min: Decimal | None = None
    possible_actual_max: Decimal | None = None


def unresolved_cell(scenario_id: str, clause: str, reason: str) -> CellResult:
    """Create the current competition-compatible unresolved placeholder."""

    return CellResult(
        scenario_id=scenario_id,
        clause=clause,
        status="COMPLIANT",
        actual=Decimal(0),
        evidence_txn_id=None,
        resolved=False,
        state=CalculationState.UNRESOLVED,
        notes=[reason],
        issues=[reason],
    )


def cell_from_execution(
    scenario_id: str,
    clause: str,
    plan: BoundExecutionPlan,
    calculation: CalculationResult,
    evidence: EvidenceResult,
    verification: VerificationResult,
) -> CellResult:
    common = {
        "scenario_id": scenario_id,
        "clause": clause,
        "specification_id": plan.specification.specification_id,
        "plan_id": plan.plan_id,
        "binding_snapshot_id": plan.binding_snapshot.binding_snapshot_id,
        "calculation_id": calculation.result_id,
        "verification_id": verification.verification_id,
        "raw": calculation.raw,
        "applicable": calculation.applicable,
        "evidence_reason": evidence.reason,
        "verification_passed": verification.passed,
        "binding_states": {
            "/".join(
                (
                    binding.query.concept_id,
                    binding.query.scope.value,
                    binding.query.query_period.value,
                )
            ): binding.state.value
            for binding in plan.binding_snapshot.bindings
        },
        "binding_details": [
            {
                "query_id": binding.query.query_id,
                "concept_id": binding.query.concept_id,
                "scope": binding.query.scope.value,
                "period": binding.query.query_period.value,
                "state": binding.state.value,
                "value": binding.value,
                "possible_min": binding.possible_min,
                "possible_max": binding.possible_max,
                "included_assertion_ids": list(binding.included_assertion_ids),
                "excluded_assertion_ids": list(binding.excluded_assertion_ids),
                "authority_decision_ids": list(binding.authority_decision_ids),
                "candidates": [
                    candidate.model_dump(mode="python")
                    for candidate in binding.candidates
                ],
            }
            for binding in plan.binding_snapshot.bindings
        ],
        "execution_trace": [
            item.model_dump(mode="python") for item in calculation.trace
        ],
        "verification_checks": [
            item.model_dump(mode="python") for item in verification.checks
        ],
        "evidence_flipping_txn_ids": list(evidence.flipping_txn_ids),
        "status_stable": (
            calculation.state is CalculationState.CALCULATED
            and verification.passed
            and all(
                binding.possible_min == binding.possible_max == binding.value
                for binding in plan.binding_snapshot.bindings
            )
        ),
        "possible_actual_min": (
            calculation.raw
            if calculation.state is CalculationState.CALCULATED
            else None
        ),
        "possible_actual_max": (
            calculation.raw
            if calculation.state is CalculationState.CALCULATED
            else None
        ),
    }
    issues = [item.code for item in calculation.issues]
    if calculation.state is not CalculationState.CALCULATED:
        return CellResult(
            **common,
            status="COMPLIANT",
            actual=Decimal(0),
            evidence_txn_id=None,
            resolved=False,
            state=calculation.state,
            notes=issues or ["calculation_unresolved"],
            issues=issues,
        )
    if not verification.passed:
        failed = [item.name for item in verification.checks if not item.passed]
        return CellResult(
            **common,
            status="COMPLIANT" if calculation.compliant else "BREACH",
            actual=calculation.reported or Decimal(0),
            evidence_txn_id=None,
            resolved=False,
            state=CalculationState.REVIEW_REQUIRED,
            notes=["independent_verification_failed"],
            issues=failed,
        )

    notes: list[str] = []
    if calculation.applicable is False:
        notes.append("springing_condition_not_met")
    if calculation.used_raw_basis:
        notes.append("material_rounding_override")
    return CellResult(
        **common,
        status="COMPLIANT" if calculation.compliant else "BREACH",
        actual=calculation.reported or Decimal(0),
        evidence_txn_id=evidence.evidence_txn_id,
        resolved=True,
        state=CalculationState.CALCULATED,
        notes=notes,
        issues=issues,
    )
