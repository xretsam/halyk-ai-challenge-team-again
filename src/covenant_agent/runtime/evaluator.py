"""P6 pure Decimal evaluator for validated bound execution plans."""

from __future__ import annotations

from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Mapping

from covenant_agent.binding.models import BindingState, BoundExecutionPlan, InputBinding
from covenant_agent.covenants.ast import Comparator
from covenant_agent.covenants.specification import (
    AbsoluteExpr,
    AddExpr,
    CompareExpr,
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
from covenant_agent.runtime.models import (
    CalculationResult,
    CalculationState,
    RuntimeIssue,
    TraceNode,
)
from covenant_agent.sources.hashing import canonical_hash

_CENTS = Decimal("0.01")
_MATERIALITY = Decimal("0.05")


class RuntimeEvaluationError(Exception):
    def __init__(self, code: str, message: str, node_id: str | None = None):
        super().__init__(message)
        self.code = code
        self.node_id = node_id


@dataclass(frozen=True)
class _Value:
    value: Decimal | bool
    unit: RuntimeUnit
    node_id: str


def execute_plan(
    plan: BoundExecutionPlan,
    *,
    overrides: Mapping[str, Decimal] | None = None,
) -> CalculationResult:
    """Execute a plan without documents, classifiers, models, or mutable state."""

    unresolved = [
        binding
        for binding in plan.binding_snapshot.bindings
        if binding.state is not BindingState.BOUND
    ]
    if unresolved:
        issues = tuple(
            RuntimeIssue(
                code=f"INPUT_{binding.state.value.upper()}",
                message=f"input {binding.query.concept_id} is {binding.state.value}",
                query_id=binding.query.query_id,
            )
            for binding in unresolved
        )
        return _result(
            plan,
            state=CalculationState.UNRESOLVED,
            issues=issues,
        )

    evaluator = _Evaluator(plan, overrides or {})
    try:
        measured = evaluator.evaluate(plan.specification.expression)
        if measured.unit is not plan.specification.unit:
            raise RuntimeEvaluationError(
                "RESULT_UNIT_MISMATCH",
                f"expression produced {measured.unit.value}, expected "
                f"{plan.specification.unit.value}",
                measured.node_id,
            )
        if isinstance(measured.value, bool):
            raise RuntimeEvaluationError(
                "NON_NUMERIC_RESULT",
                "covenant expression produced a Boolean",
                measured.node_id,
            )

        applicable = True
        applicability = plan.specification.applicability
        if applicability is not None:
            trigger = evaluator.evaluate(applicability.expression)
            if trigger.unit is not applicability.unit or isinstance(trigger.value, bool):
                raise RuntimeEvaluationError(
                    "APPLICABILITY_UNIT_MISMATCH",
                    "applicability expression has incompatible type",
                    trigger.node_id,
                )
            applicable = _compare(
                applicability.comparator,
                trigger.value,
                applicability.threshold,
            )

        raw = measured.value
        reported = raw.quantize(_CENTS, rounding=ROUND_HALF_UP)
        raw_verdict = _compare(
            plan.specification.comparator,
            raw,
            plan.specification.threshold,
        )
        reported_verdict = _compare(
            plan.specification.comparator,
            reported,
            plan.specification.threshold,
        )
        used_raw_basis = False
        compliant = raw_verdict
        if raw_verdict != reported_verdict:
            deviation = abs(raw - reported) / abs(raw) if raw else Decimal(0)
            used_raw_basis = deviation >= _MATERIALITY
            compliant = raw_verdict if used_raw_basis else reported_verdict
        if not applicable:
            compliant = True
        return _result(
            plan,
            state=CalculationState.CALCULATED,
            raw=raw,
            reported=reported,
            compliant=compliant,
            applicable=applicable,
            used_raw_basis=used_raw_basis,
            trace=evaluator.trace,
        )
    except RuntimeEvaluationError as exc:
        state = (
            CalculationState.UNRESOLVED
            if exc.code in {"ZERO_DENOMINATOR", "MISSING_BINDING"}
            else CalculationState.ERROR
        )
        return _result(
            plan,
            state=state,
            trace=evaluator.trace,
            issues=(
                RuntimeIssue(
                    code=exc.code,
                    message=str(exc),
                    node_id=exc.node_id,
                ),
            ),
        )


class _Evaluator:
    def __init__(self, plan: BoundExecutionPlan, overrides: Mapping[str, Decimal]):
        self.plan = plan
        self.overrides = overrides
        self.trace: tuple[TraceNode, ...] = ()
        self._trace_items: list[TraceNode] = []
        self._definitions = {
            item.definition_id: item.expression
            for item in plan.specification.definitions
        }
        self._definition_stack: list[str] = []
        self._bindings = {
            (
                item.query.concept_id,
                item.query.scope.value,
                item.query.query_period.value,
            ): item
            for item in plan.binding_snapshot.bindings
        }

    def evaluate(self, expression: Expression) -> _Value:
        value = self._evaluate(expression)
        self.trace = tuple(self._trace_items)
        return value

    def _evaluate(self, expression: Expression) -> _Value:
        node_id = canonical_hash(
            {
                "schema": "runtime_expression_node/v1",
                "expression": expression.model_dump(mode="python"),
            }
        )
        if isinstance(expression, InputExpr):
            binding = self._bindings.get(
                (
                    expression.concept_id,
                    expression.scope.value,
                    expression.period.value,
                )
            )
            if binding is None or binding.value is None:
                raise RuntimeEvaluationError(
                    "MISSING_BINDING",
                    f"no bound input for {expression.concept_id}",
                    node_id,
                )
            raw = self.overrides.get(binding.query.query_id, binding.value)
            return self._record(node_id, expression.op, binding.query.unit, raw)
        if isinstance(expression, LiteralExpr):
            return self._record(node_id, expression.op, expression.unit, expression.value)
        if isinstance(expression, DefinitionRefExpr):
            if expression.definition_id in self._definition_stack:
                raise RuntimeEvaluationError(
                    "DEFINITION_CYCLE",
                    f"cyclic definition {expression.definition_id}",
                    node_id,
                )
            target = self._definitions.get(expression.definition_id)
            if target is None:
                raise RuntimeEvaluationError(
                    "UNKNOWN_DEFINITION",
                    f"unknown definition {expression.definition_id}",
                    node_id,
                )
            self._definition_stack.append(expression.definition_id)
            result = self._evaluate(target)
            self._definition_stack.pop()
            return self._record(
                node_id,
                expression.op,
                result.unit,
                result.value,
                (result.node_id,),
            )
        if isinstance(expression, (AddExpr, SumExpr, MinExpr, MaxExpr)):
            values = [self._evaluate(item) for item in expression.operands]
            unit = _same_numeric_unit(values, node_id)
            decimals = [_decimal(item, node_id) for item in values]
            if not decimals:
                raise RuntimeEvaluationError(
                    "EMPTY_OPERATION",
                    f"{expression.op} requires at least one operand",
                    node_id,
                )
            if isinstance(expression, (AddExpr, SumExpr)):
                result = sum(decimals, start=Decimal(0))
            elif isinstance(expression, MinExpr):
                result = min(decimals)
            else:
                result = max(decimals)
            return self._record(
                node_id,
                expression.op,
                unit,
                result,
                tuple(item.node_id for item in values),
            )
        if isinstance(expression, SubtractExpr):
            left = self._evaluate(expression.minuend)
            right = self._evaluate(expression.subtrahend)
            unit = _same_numeric_unit((left, right), node_id)
            return self._record(
                node_id,
                expression.op,
                unit,
                _decimal(left, node_id) - _decimal(right, node_id),
                (left.node_id, right.node_id),
            )
        if isinstance(expression, MultiplyExpr):
            left = self._evaluate(expression.left)
            right = self._evaluate(expression.right)
            if RuntimeUnit.BOOLEAN in {left.unit, right.unit}:
                raise _type_error(node_id, "cannot multiply Boolean values")
            if left.unit is RuntimeUnit.MONEY and right.unit is RuntimeUnit.MONEY:
                raise _type_error(node_id, "money multiplied by money has no supported unit")
            unit = (
                RuntimeUnit.MONEY
                if RuntimeUnit.MONEY in {left.unit, right.unit}
                else RuntimeUnit.NUMBER
            )
            return self._record(
                node_id,
                expression.op,
                unit,
                _decimal(left, node_id) * _decimal(right, node_id),
                (left.node_id, right.node_id),
            )
        if isinstance(expression, DivideExpr):
            numerator = self._evaluate(expression.numerator)
            denominator = self._evaluate(expression.denominator)
            if RuntimeUnit.BOOLEAN in {numerator.unit, denominator.unit}:
                raise _type_error(node_id, "cannot divide Boolean values")
            divisor = _decimal(denominator, node_id)
            if divisor == 0:
                raise RuntimeEvaluationError(
                    "ZERO_DENOMINATOR",
                    "division denominator is zero",
                    node_id,
                )
            if numerator.unit is RuntimeUnit.NUMBER and denominator.unit is RuntimeUnit.MONEY:
                raise _type_error(node_id, "number divided by money is unsupported")
            unit = (
                RuntimeUnit.NUMBER
                if numerator.unit is denominator.unit
                else numerator.unit
            )
            return self._record(
                node_id,
                expression.op,
                unit,
                _decimal(numerator, node_id) / divisor,
                (numerator.node_id, denominator.node_id),
            )
        if isinstance(expression, AbsoluteExpr):
            operand = self._evaluate(expression.operand)
            if operand.unit is RuntimeUnit.BOOLEAN:
                raise _type_error(node_id, "cannot take absolute value of Boolean")
            return self._record(
                node_id,
                expression.op,
                operand.unit,
                abs(_decimal(operand, node_id)),
                (operand.node_id,),
            )
        if isinstance(expression, CompareExpr):
            left = self._evaluate(expression.left)
            right = self._evaluate(expression.right)
            if left.unit is not right.unit or left.unit is RuntimeUnit.BOOLEAN:
                raise _type_error(node_id, "comparison operands have incompatible units")
            return self._record(
                node_id,
                expression.op,
                RuntimeUnit.BOOLEAN,
                _compare(
                    expression.comparator,
                    _decimal(left, node_id),
                    _decimal(right, node_id),
                ),
                (left.node_id, right.node_id),
            )
        if isinstance(expression, ConditionalExpr):
            condition = self._evaluate(expression.condition)
            if condition.unit is not RuntimeUnit.BOOLEAN or not isinstance(condition.value, bool):
                raise _type_error(node_id, "conditional requires a Boolean condition")
            selected = self._evaluate(
                expression.when_true if condition.value else expression.when_false
            )
            return self._record(
                node_id,
                expression.op,
                selected.unit,
                selected.value,
                (condition.node_id, selected.node_id),
            )
        raise RuntimeEvaluationError(
            "UNKNOWN_OPERATION",
            f"unsupported expression node {type(expression).__name__}",
            node_id,
        )

    def _record(
        self,
        node_id: str,
        operation: str,
        unit: RuntimeUnit,
        value: Decimal | bool,
        dependencies: tuple[str, ...] = (),
    ) -> _Value:
        self._trace_items.append(
            TraceNode(
                node_id=node_id,
                operation=operation,
                unit=unit,
                value=value,
                dependencies=dependencies,
            )
        )
        return _Value(value=value, unit=unit, node_id=node_id)


def _same_numeric_unit(values, node_id: str) -> RuntimeUnit:
    units = {item.unit for item in values}
    if len(units) != 1 or RuntimeUnit.BOOLEAN in units:
        raise _type_error(node_id, "operation requires matching numeric units")
    return next(iter(units))


def _decimal(value: _Value, node_id: str) -> Decimal:
    if isinstance(value.value, bool):
        raise _type_error(node_id, "numeric value required")
    return value.value


def _type_error(node_id: str, message: str) -> RuntimeEvaluationError:
    return RuntimeEvaluationError("TYPE_MISMATCH", message, node_id)


def _compare(comparator: Comparator, left: Decimal, right: Decimal) -> bool:
    if comparator is Comparator.LE:
        return left <= right
    if comparator is Comparator.GE:
        return left >= right
    if comparator is Comparator.LT:
        return left < right
    if comparator is Comparator.GT:
        return left > right
    raise RuntimeEvaluationError("UNKNOWN_COMPARATOR", str(comparator))


def _result(
    plan: BoundExecutionPlan,
    *,
    state: CalculationState,
    raw: Decimal | None = None,
    reported: Decimal | None = None,
    compliant: bool | None = None,
    applicable: bool | None = None,
    used_raw_basis: bool = False,
    trace: tuple[TraceNode, ...] = (),
    issues: tuple[RuntimeIssue, ...] = (),
) -> CalculationResult:
    payload = {
        "schema": "calculation_result/v1",
        "plan_id": plan.plan_id,
        "state": state,
        "raw": raw,
        "reported": reported,
        "compliant": compliant,
        "applicable": applicable,
        "used_raw_basis": used_raw_basis,
        "trace": [item.model_dump(mode="python") for item in trace],
        "issues": [item.model_dump(mode="python") for item in issues],
    }
    return CalculationResult(result_id=canonical_hash(payload), **_without_schema(payload))


def _without_schema(payload: dict[str, object]) -> dict[str, object]:
    return {key: value for key, value in payload.items() if key != "schema"}
