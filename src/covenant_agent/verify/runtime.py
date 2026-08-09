"""P7 independent reconstruction of bindings, arithmetic, and decisions."""

from __future__ import annotations

from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, model_validator

from covenant_agent.binding.models import (
    BoundExecutionPlan,
    CandidateDispositionKind,
)
from covenant_agent.covenants.ast import Comparator
from covenant_agent.covenants.specification import (
    AbsoluteExpr,
    AddExpr,
    ConditionalExpr,
    DefinitionRefExpr,
    DivideExpr,
    Expression,
    InputExpr,
    LiteralExpr,
    MaxExpr,
    MinExpr,
    MultiplyExpr,
    RuntimeUnit,
    SubtractExpr,
    SumExpr,
)
from covenant_agent.facts.extraction import ResolvedFacts
from covenant_agent.runtime.models import CalculationResult, CalculationState
from covenant_agent.sources.hashing import canonical_hash

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class VerificationCheck(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    passed: bool
    message: str


class VerificationResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    verification_id: Sha256
    plan_id: Sha256
    passed: bool
    checks: tuple[VerificationCheck, ...]

    @model_validator(mode="after")
    def _identity_must_match(self) -> "VerificationResult":
        expected = canonical_hash(
            {
                "schema": "verification_result/v1",
                "plan_id": self.plan_id,
                "passed": self.passed,
                "checks": [item.model_dump(mode="python") for item in self.checks],
            }
        )
        if self.verification_id != expected:
            raise ValueError("verification ID does not match its checks")
        return self


def verify_execution(
    plan: BoundExecutionPlan,
    calculation: CalculationResult,
    facts: ResolvedFacts,
) -> VerificationResult:
    """Reconstruct the result without calling the primary runtime evaluator."""

    checks: list[VerificationCheck] = []
    specification_identity = (
        plan.specification.specification_id
        == canonical_hash(plan.specification.semantic_payload())
    )
    checks.append(
        _check(
            "specification_identity",
            specification_identity,
            "semantic specification hash",
        )
    )
    binding_identities = all(
        binding.query.query_id
        == canonical_hash(binding.query.semantic_payload())
        and binding.binding_id == canonical_hash(binding.semantic_payload())
        for binding in plan.binding_snapshot.bindings
    )
    snapshot_identity = (
        plan.binding_snapshot.binding_snapshot_id
        == canonical_hash(plan.binding_snapshot.semantic_payload())
    )
    checks.append(
        _check(
            "binding_identities",
            binding_identities and snapshot_identity,
            "query, binding, and snapshot hashes",
        )
    )
    expected_plan_id = canonical_hash(
        {
            "schema": "bound_execution_plan/v1",
            "specification_id": plan.specification.specification_id,
            "binding_snapshot_id": plan.binding_snapshot.binding_snapshot_id,
        }
    )
    checks.append(
        _check("plan_identity", plan.plan_id == expected_plan_id, "plan hash")
    )
    accepted_assertions = {
        *(item.fact_id for item in facts.accepted.fact_snapshot.facts),
        *(item.event_id for item in facts.accepted.adjustments),
    }
    checks.append(
        _check(
            "accepted_assertions",
            all(
                assertion_id in accepted_assertions
                for binding in plan.binding_snapshot.bindings
                for assertion_id in binding.included_assertion_ids
            ),
            "every included assertion belongs to the accepted fact bundle",
        )
    )
    checks.append(
        _check(
            "fact_bundle_identity",
            plan.binding_snapshot.fact_bundle_id == facts.accepted.bundle_id,
            "bound fact bundle matches resolved facts",
        )
    )
    interval_contract = all(
        (
            binding.value is not None
            and binding.possible_min == binding.value
            and binding.possible_max == binding.value
        )
        if binding.state.value == "bound"
        else binding.value is None
        for binding in plan.binding_snapshot.bindings
    )
    checks.append(
        _check(
            "binding_intervals",
            interval_contract,
            "bound inputs are exact and unresolved inputs retain intervals",
        )
    )
    checks.append(
        _check(
            "claim_resolution_identity",
            plan.binding_snapshot.claim_resolution_id
            == facts.resolution.resolution_id,
            "bound authority decisions match resolution",
        )
    )

    all_bindings_reconstruct = True
    for binding in plan.binding_snapshot.bindings:
        if binding.value is None:
            continue
        reconstructed = sum(
            (
                candidate.contribution
                for candidate in binding.candidates
                if candidate.disposition is CandidateDispositionKind.INCLUDED
                and candidate.contribution is not None
            ),
            start=Decimal(0),
        )
        if reconstructed != binding.value:
            all_bindings_reconstruct = False
            break
    checks.append(
        _check(
            "binding_reconstruction",
            all_bindings_reconstruct,
            "included candidate contributions reconstruct every bound value",
        )
    )

    if calculation.state is CalculationState.CALCULATED:
        try:
            independent = _IndependentEvaluator(plan).evaluate(
                plan.specification.expression
            )
            raw_matches = (
                independent.unit is plan.specification.unit
                and independent.value == calculation.raw
            )
            checks.append(
                _check(
                    "independent_arithmetic",
                    raw_matches,
                    "independent expression evaluation matches raw actual",
                )
            )
            if isinstance(independent.value, bool):
                reported_matches = False
                status_matches = False
            else:
                reported = independent.value.quantize(
                    Decimal("0.01"),
                    rounding=ROUND_HALF_UP,
                )
                reported_matches = reported == calculation.reported
                applicability = plan.specification.applicability
                independently_applicable = True
                if applicability is not None:
                    trigger = _IndependentEvaluator(plan).evaluate(
                        applicability.expression
                    )
                    independently_applicable = _compare(
                        applicability.comparator,
                        _number(trigger),
                        applicability.threshold,
                    )
                raw_verdict = _compare(
                    plan.specification.comparator,
                    independent.value,
                    plan.specification.threshold,
                )
                reported_verdict = _compare(
                    plan.specification.comparator,
                    reported,
                    plan.specification.threshold,
                )
                if raw_verdict != reported_verdict:
                    deviation = (
                        abs(independent.value - reported) / abs(independent.value)
                        if independent.value
                        else Decimal(0)
                    )
                    independent_compliant = (
                        raw_verdict if deviation >= Decimal("0.05") else reported_verdict
                    )
                else:
                    independent_compliant = raw_verdict
                if not independently_applicable:
                    independent_compliant = True
                status_matches = (
                    independently_applicable == calculation.applicable
                    and independent_compliant == calculation.compliant
                )
            checks.append(
                _check(
                    "reported_value",
                    reported_matches,
                    "independent rounding matches reported actual",
                )
            )
            checks.append(
                _check(
                    "applicability_and_status",
                    status_matches,
                    "independent applicability and threshold decision match",
                )
            )
        except (KeyError, TypeError, ValueError, ZeroDivisionError) as exc:
            checks.append(
                _check(
                    "independent_arithmetic",
                    False,
                    f"independent evaluation failed: {type(exc).__name__}",
                )
            )
    else:
        checks.append(
            _check(
                "unresolved_visibility",
                bool(calculation.issues),
                "unresolved calculation carries typed issues",
            )
        )

    return _result(plan, tuple(checks))


class _IndependentValue:
    def __init__(self, value: Decimal | bool, unit: RuntimeUnit):
        self.value = value
        self.unit = unit


class _IndependentEvaluator:
    def __init__(self, plan: BoundExecutionPlan):
        self.bindings = {
            (
                item.query.concept_id,
                item.query.scope.value,
                item.query.query_period.value,
            ): item
            for item in plan.binding_snapshot.bindings
        }
        self.definitions = {
            item.definition_id: item.expression for item in plan.specification.definitions
        }

    def evaluate(self, node: Expression) -> _IndependentValue:
        if isinstance(node, InputExpr):
            binding = self.bindings[(node.concept_id, node.scope.value, node.period.value)]
            if binding.value is None:
                raise ValueError("unbound input")
            return _IndependentValue(binding.value, binding.query.unit)
        if isinstance(node, LiteralExpr):
            return _IndependentValue(node.value, node.unit)
        if isinstance(node, DefinitionRefExpr):
            return self.evaluate(self.definitions[node.definition_id])
        if isinstance(node, (AddExpr, SumExpr, MinExpr, MaxExpr)):
            values = [self.evaluate(item) for item in node.operands]
            unit = _matching_unit(values)
            numbers = [_number(item) for item in values]
            if isinstance(node, (AddExpr, SumExpr)):
                value = sum(numbers, start=Decimal(0))
            elif isinstance(node, MinExpr):
                value = min(numbers)
            else:
                value = max(numbers)
            return _IndependentValue(value, unit)
        if isinstance(node, SubtractExpr):
            left, right = self.evaluate(node.minuend), self.evaluate(node.subtrahend)
            return _IndependentValue(
                _number(left) - _number(right),
                _matching_unit((left, right)),
            )
        if isinstance(node, MultiplyExpr):
            left, right = self.evaluate(node.left), self.evaluate(node.right)
            if left.unit is RuntimeUnit.MONEY and right.unit is RuntimeUnit.MONEY:
                raise TypeError("money squared")
            unit = RuntimeUnit.MONEY if RuntimeUnit.MONEY in {left.unit, right.unit} else RuntimeUnit.NUMBER
            return _IndependentValue(_number(left) * _number(right), unit)
        if isinstance(node, DivideExpr):
            left, right = self.evaluate(node.numerator), self.evaluate(node.denominator)
            divisor = _number(right)
            if divisor == 0:
                raise ZeroDivisionError
            unit = RuntimeUnit.NUMBER if left.unit is right.unit else left.unit
            return _IndependentValue(_number(left) / divisor, unit)
        if isinstance(node, AbsoluteExpr):
            value = self.evaluate(node.operand)
            return _IndependentValue(abs(_number(value)), value.unit)
        if isinstance(node, ConditionalExpr):
            condition = self.evaluate(node.condition)
            if not isinstance(condition.value, bool):
                raise TypeError("condition is not Boolean")
            return self.evaluate(node.when_true if condition.value else node.when_false)
        # CompareExpr is intentionally recognized structurally to keep this
        # implementation independent from the primary evaluator's dispatch.
        if getattr(node, "op", None) == "compare":
            left, right = self.evaluate(node.left), self.evaluate(node.right)
            if left.unit is not right.unit:
                raise TypeError("comparison unit mismatch")
            return _IndependentValue(
                _compare(node.comparator, _number(left), _number(right)),
                RuntimeUnit.BOOLEAN,
            )
        raise TypeError(type(node).__name__)


def _matching_unit(values) -> RuntimeUnit:
    units = {item.unit for item in values}
    if len(units) != 1 or RuntimeUnit.BOOLEAN in units:
        raise TypeError("unit mismatch")
    return next(iter(units))


def _number(value: _IndependentValue) -> Decimal:
    if isinstance(value.value, bool):
        raise TypeError("numeric value required")
    return value.value


def _compare(comparator: Comparator, left: Decimal, right: Decimal) -> bool:
    return {
        Comparator.LE: left <= right,
        Comparator.GE: left >= right,
        Comparator.LT: left < right,
        Comparator.GT: left > right,
    }[comparator]


def _check(name: str, passed: bool, message: str) -> VerificationCheck:
    return VerificationCheck(name=name, passed=passed, message=message)


def _result(
    plan: BoundExecutionPlan,
    checks: tuple[VerificationCheck, ...],
) -> VerificationResult:
    passed = all(item.passed for item in checks)
    payload = {
        "schema": "verification_result/v1",
        "plan_id": plan.plan_id,
        "passed": passed,
        "checks": [item.model_dump(mode="python") for item in checks],
    }
    return VerificationResult(
        verification_id=canonical_hash(payload),
        plan_id=plan.plan_id,
        passed=passed,
        checks=checks,
    )
