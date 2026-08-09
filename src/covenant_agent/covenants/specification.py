"""P4 semantic covenant specification and closed expression vocabulary."""

from __future__ import annotations

import re
from collections.abc import Iterable
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from covenant_agent.covenants.ast import (
    Add,
    Comparator,
    Covenant,
    Ebitda,
    Expression as LegacyExpression,
    Max,
    MetricLeaf,
    Period,
    Ratio,
    Scope,
    Subtract,
    Unit,
)
from covenant_agent.covenants.numbers import numbers_in
from covenant_agent.facts.models import (
    ConceptRegistry,
    EntityScope,
    TemporalType,
    ValueType,
)
from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.location import all_span_references, references_for_terms
from covenant_agent.sources.models import DocumentSource, SourceReference

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_IDENTIFIER = re.compile(r"^[a-z][a-z0-9]*(?:[._][a-z0-9]+)*$")


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class RuntimeUnit(StrEnum):
    MONEY = "money"
    NUMBER = "number"
    BOOLEAN = "boolean"


class QueryPeriod(StrEnum):
    FULL = "full"
    FOURTH_QUARTER = "fourth_quarter"
    PERIOD_END = "period_end"


class SpecificationOrigin(StrEnum):
    DETERMINISTIC = "deterministic"
    MODEL_PROPOSAL = "model_proposal"


class CoverageDisposition(StrEnum):
    COVERED = "covered"
    NON_COMPUTATIONAL = "non_computational"
    AMBIGUOUS = "ambiguous"
    UNSUPPORTED = "unsupported"


class InputExpr(_FrozenModel):
    op: Literal["input"] = "input"
    concept_id: str
    scope: EntityScope = EntityScope.BORROWER
    period: QueryPeriod = QueryPeriod.FULL


class LiteralExpr(_FrozenModel):
    op: Literal["literal"] = "literal"
    value: Decimal
    unit: RuntimeUnit

    @field_validator("value", mode="before")
    @classmethod
    def _literal_must_not_be_float(cls, value: object) -> object:
        if isinstance(value, float):
            raise ValueError("binary floats cannot enter covenant specifications")
        return value

    @field_validator("value")
    @classmethod
    def _literal_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("literal must be finite")
        return value


class DefinitionRefExpr(_FrozenModel):
    op: Literal["definition"] = "definition"
    definition_id: str


class AddExpr(_FrozenModel):
    op: Literal["add"] = "add"
    operands: tuple["Expression", ...]


class SubtractExpr(_FrozenModel):
    op: Literal["subtract"] = "subtract"
    minuend: "Expression"
    subtrahend: "Expression"


class MultiplyExpr(_FrozenModel):
    op: Literal["multiply"] = "multiply"
    left: "Expression"
    right: "Expression"


class DivideExpr(_FrozenModel):
    op: Literal["divide"] = "divide"
    numerator: "Expression"
    denominator: "Expression"


class MinExpr(_FrozenModel):
    op: Literal["min"] = "min"
    operands: tuple["Expression", ...]


class MaxExpr(_FrozenModel):
    op: Literal["max"] = "max"
    operands: tuple["Expression", ...]


class AbsoluteExpr(_FrozenModel):
    op: Literal["absolute"] = "absolute"
    operand: "Expression"


class SumExpr(_FrozenModel):
    op: Literal["sum"] = "sum"
    operands: tuple["Expression", ...]


class CompareExpr(_FrozenModel):
    op: Literal["compare"] = "compare"
    left: "Expression"
    comparator: Comparator
    right: "Expression"


class ConditionalExpr(_FrozenModel):
    op: Literal["conditional"] = "conditional"
    condition: CompareExpr
    when_true: "Expression"
    when_false: "Expression"


Expression = Annotated[
    InputExpr
    | LiteralExpr
    | DefinitionRefExpr
    | AddExpr
    | SubtractExpr
    | MultiplyExpr
    | DivideExpr
    | MinExpr
    | MaxExpr
    | AbsoluteExpr
    | SumExpr
    | CompareExpr
    | ConditionalExpr,
    Field(discriminator="op"),
]


for _expression_model in (
    AddExpr,
    SubtractExpr,
    MultiplyExpr,
    DivideExpr,
    MinExpr,
    MaxExpr,
    AbsoluteExpr,
    SumExpr,
    CompareExpr,
    ConditionalExpr,
):
    _expression_model.model_rebuild()


class LocalDefinition(_FrozenModel):
    definition_id: str
    expression: Expression

    @field_validator("definition_id")
    @classmethod
    def _definition_id_must_be_semantic(cls, value: str) -> str:
        if not _IDENTIFIER.fullmatch(value):
            raise ValueError("invalid local definition id")
        return value


class ClauseCoverage(_FrozenModel):
    source_ref: SourceReference
    disposition: CoverageDisposition
    reason: str


class ApplicabilitySpec(_FrozenModel):
    expression: Expression
    comparator: Comparator
    threshold: Decimal
    unit: RuntimeUnit

    @field_validator("threshold", mode="before")
    @classmethod
    def _threshold_must_not_be_float(cls, value: object) -> object:
        if isinstance(value, float):
            raise ValueError("binary floats cannot enter applicability")
        return value


class CovenantSpecification(_FrozenModel):
    specification_id: Sha256
    clause: str
    expression: Expression
    comparator: Comparator
    threshold: Decimal
    unit: RuntimeUnit
    period_start: date
    period_end: date
    definitions: tuple[LocalDefinition, ...] = ()
    applicability: ApplicabilitySpec | None = None
    coverage: tuple[ClauseCoverage, ...]
    origin: SpecificationOrigin
    registry_sha256: Sha256
    source_document_id: Sha256

    @field_validator("threshold", mode="before")
    @classmethod
    def _threshold_must_not_be_float(cls, value: object) -> object:
        if isinstance(value, float):
            raise ValueError("binary floats cannot enter covenant specifications")
        return value

    @model_validator(mode="after")
    def _specification_must_be_complete_and_identified(self) -> "CovenantSpecification":
        if not self.coverage:
            raise ValueError("covenant specification requires source-span coverage")
        if self.period_end < self.period_start:
            raise ValueError("covenant period end precedes its start")
        definition_ids = [item.definition_id for item in self.definitions]
        if len(definition_ids) != len(set(definition_ids)):
            raise ValueError("duplicate local definition id")
        if definition_ids != sorted(definition_ids):
            raise ValueError("local definitions must be deterministically ordered")
        expected = canonical_hash(self.semantic_payload())
        if self.specification_id != expected:
            raise ValueError("specification ID does not match its semantics")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "covenant_specification/v1",
            "clause": self.clause,
            "expression": self.expression.model_dump(mode="python"),
            "comparator": self.comparator,
            "threshold": self.threshold,
            "unit": self.unit,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "definitions": [
                item.model_dump(mode="python") for item in self.definitions
            ],
            "applicability": (
                self.applicability.model_dump(mode="python")
                if self.applicability is not None
                else None
            ),
            "coverage": [item.model_dump(mode="python") for item in self.coverage],
            "origin": self.origin,
            "registry_sha256": self.registry_sha256,
            "source_document_id": self.source_document_id,
        }


def expression_inputs(
    expression: Expression,
    definitions: Iterable[LocalDefinition] = (),
) -> tuple[InputExpr, ...]:
    by_definition = {item.definition_id: item.expression for item in definitions}
    found: dict[str, InputExpr] = {}

    def visit(node: Expression, stack: tuple[str, ...] = ()) -> None:
        if isinstance(node, InputExpr):
            key = canonical_hash(node.model_dump(mode="python"))
            found[key] = node
        elif isinstance(node, DefinitionRefExpr):
            if node.definition_id in stack:
                raise ValueError("cyclic local definition")
            target = by_definition.get(node.definition_id)
            if target is None:
                raise ValueError(f"unknown local definition {node.definition_id!r}")
            visit(target, (*stack, node.definition_id))
        elif isinstance(node, (AddExpr, MinExpr, MaxExpr, SumExpr)):
            for operand in node.operands:
                visit(operand, stack)
        elif isinstance(node, SubtractExpr):
            visit(node.minuend, stack)
            visit(node.subtrahend, stack)
        elif isinstance(node, (MultiplyExpr, CompareExpr)):
            visit(node.left, stack)
            visit(node.right, stack)
        elif isinstance(node, DivideExpr):
            visit(node.numerator, stack)
            visit(node.denominator, stack)
        elif isinstance(node, AbsoluteExpr):
            visit(node.operand, stack)
        elif isinstance(node, ConditionalExpr):
            visit(node.condition, stack)
            visit(node.when_true, stack)
            visit(node.when_false, stack)

    visit(expression)
    return tuple(found[key] for key in sorted(found))


def expression_literals(
    expression: Expression,
    definitions: Iterable[LocalDefinition] = (),
) -> tuple[LiteralExpr, ...]:
    by_definition = {item.definition_id: item.expression for item in definitions}
    found: dict[str, LiteralExpr] = {}

    def visit(node: Expression, stack: tuple[str, ...] = ()) -> None:
        if isinstance(node, LiteralExpr):
            found[canonical_hash(node.model_dump(mode="python"))] = node
        elif isinstance(node, DefinitionRefExpr):
            if node.definition_id in stack:
                raise ValueError("cyclic local definition")
            target = by_definition.get(node.definition_id)
            if target is None:
                raise ValueError(f"unknown local definition {node.definition_id!r}")
            visit(target, (*stack, node.definition_id))
        elif isinstance(node, (AddExpr, MinExpr, MaxExpr, SumExpr)):
            for operand in node.operands:
                visit(operand, stack)
        elif isinstance(node, SubtractExpr):
            visit(node.minuend, stack)
            visit(node.subtrahend, stack)
        elif isinstance(node, (MultiplyExpr, CompareExpr)):
            visit(node.left, stack)
            visit(node.right, stack)
        elif isinstance(node, DivideExpr):
            visit(node.numerator, stack)
            visit(node.denominator, stack)
        elif isinstance(node, AbsoluteExpr):
            visit(node.operand, stack)
        elif isinstance(node, ConditionalExpr):
            visit(node.condition, stack)
            visit(node.when_true, stack)
            visit(node.when_false, stack)

    visit(expression)
    return tuple(found[key] for key in sorted(found))


def validate_expression_contract(
    expression: Expression,
    definitions: Iterable[LocalDefinition],
    registry: ConceptRegistry,
    *,
    expected_unit: RuntimeUnit,
    max_depth: int = 8,
    max_nodes: int = 64,
) -> None:
    """Reject invalid concepts, graphs, periods, scopes, and units pre-runtime."""

    ordered = tuple(definitions)
    by_definition = {item.definition_id: item.expression for item in ordered}
    node_budget = [max_nodes]

    def infer(
        node: Expression,
        *,
        depth: int,
        definition_stack: tuple[str, ...] = (),
    ) -> RuntimeUnit:
        if depth > max_depth:
            raise ValueError("expression nests too deeply")
        node_budget[0] -= 1
        if node_budget[0] < 0:
            raise ValueError("expression has too many nodes")
        if isinstance(node, InputExpr):
            concept = registry.get(node.concept_id)
            if concept is None:
                raise ValueError(
                    f"specification uses unregistered concept {node.concept_id!r}"
                )
            if node.scope not in concept.allowed_scopes:
                raise ValueError(
                    f"concept {node.concept_id!r} does not allow {node.scope.value} scope"
                )
            if (
                concept.temporal_type is TemporalType.DURATION
                and node.period is QueryPeriod.PERIOD_END
            ):
                raise ValueError(
                    f"duration concept {node.concept_id!r} cannot use period_end"
                )
            if (
                concept.temporal_type is TemporalType.INSTANT
                and node.period is not QueryPeriod.PERIOD_END
            ):
                raise ValueError(
                    f"instant concept {node.concept_id!r} requires period_end"
                )
            if concept.value_type is ValueType.MONEY:
                return RuntimeUnit.MONEY
            if concept.value_type is ValueType.BOOLEAN:
                return RuntimeUnit.BOOLEAN
            if concept.value_type in {
                ValueType.RATIO,
                ValueType.PERCENTAGE,
                ValueType.COUNT,
            }:
                return RuntimeUnit.NUMBER
            raise ValueError(
                f"concept {node.concept_id!r} has unsupported runtime type "
                f"{concept.value_type.value}"
            )
        if isinstance(node, LiteralExpr):
            if node.unit is RuntimeUnit.BOOLEAN:
                raise ValueError("Boolean literals are not part of the numeric literal contract")
            return node.unit
        if isinstance(node, DefinitionRefExpr):
            if node.definition_id in definition_stack:
                raise ValueError("cyclic local definition")
            target = by_definition.get(node.definition_id)
            if target is None:
                raise ValueError(f"unknown local definition {node.definition_id!r}")
            return infer(
                target,
                depth=depth + 1,
                definition_stack=(*definition_stack, node.definition_id),
            )
        if isinstance(node, (AddExpr, SumExpr, MinExpr, MaxExpr)):
            if len(node.operands) < 2:
                raise ValueError(f"{node.op} requires at least two operands")
            units = {
                infer(item, depth=depth + 1, definition_stack=definition_stack)
                for item in node.operands
            }
            if len(units) != 1 or RuntimeUnit.BOOLEAN in units:
                raise ValueError(f"{node.op} operands have incompatible units")
            return next(iter(units))
        if isinstance(node, SubtractExpr):
            units = {
                infer(node.minuend, depth=depth + 1, definition_stack=definition_stack),
                infer(node.subtrahend, depth=depth + 1, definition_stack=definition_stack),
            }
            if len(units) != 1 or RuntimeUnit.BOOLEAN in units:
                raise ValueError("subtract operands have incompatible units")
            return next(iter(units))
        if isinstance(node, MultiplyExpr):
            left = infer(node.left, depth=depth + 1, definition_stack=definition_stack)
            right = infer(node.right, depth=depth + 1, definition_stack=definition_stack)
            if RuntimeUnit.BOOLEAN in {left, right}:
                raise ValueError("cannot multiply Boolean values")
            if left is RuntimeUnit.MONEY and right is RuntimeUnit.MONEY:
                raise ValueError("money multiplied by money is unsupported")
            return RuntimeUnit.MONEY if RuntimeUnit.MONEY in {left, right} else RuntimeUnit.NUMBER
        if isinstance(node, DivideExpr):
            numerator = infer(
                node.numerator,
                depth=depth + 1,
                definition_stack=definition_stack,
            )
            denominator = infer(
                node.denominator,
                depth=depth + 1,
                definition_stack=definition_stack,
            )
            if RuntimeUnit.BOOLEAN in {numerator, denominator}:
                raise ValueError("cannot divide Boolean values")
            if numerator is RuntimeUnit.NUMBER and denominator is RuntimeUnit.MONEY:
                raise ValueError("number divided by money is unsupported")
            return RuntimeUnit.NUMBER if numerator is denominator else numerator
        if isinstance(node, AbsoluteExpr):
            unit = infer(node.operand, depth=depth + 1, definition_stack=definition_stack)
            if unit is RuntimeUnit.BOOLEAN:
                raise ValueError("cannot take the absolute value of a Boolean")
            return unit
        if isinstance(node, CompareExpr):
            left = infer(node.left, depth=depth + 1, definition_stack=definition_stack)
            right = infer(node.right, depth=depth + 1, definition_stack=definition_stack)
            if left is not right or left is RuntimeUnit.BOOLEAN:
                raise ValueError("comparison operands have incompatible units")
            return RuntimeUnit.BOOLEAN
        if isinstance(node, ConditionalExpr):
            condition = infer(
                node.condition,
                depth=depth + 1,
                definition_stack=definition_stack,
            )
            when_true = infer(
                node.when_true,
                depth=depth + 1,
                definition_stack=definition_stack,
            )
            when_false = infer(
                node.when_false,
                depth=depth + 1,
                definition_stack=definition_stack,
            )
            if condition is not RuntimeUnit.BOOLEAN or when_true is not when_false:
                raise ValueError("conditional expression has incompatible branches")
            return when_true
        raise ValueError(f"unsupported expression node {type(node).__name__}")

    inferred = infer(expression, depth=0)
    if inferred is not expected_unit:
        raise ValueError(
            f"expression unit {inferred.value} does not match declared {expected_unit.value}"
        )
    # Validate every declared definition, including an accidentally orphaned one.
    for definition in ordered:
        infer(
            definition.expression,
            depth=0,
            definition_stack=(definition.definition_id,),
        )


def make_specification(
    *,
    clause: str,
    expression: Expression,
    comparator: Comparator,
    threshold: Decimal,
    unit: RuntimeUnit,
    period_start: date,
    period_end: date,
    coverage: Iterable[ClauseCoverage],
    origin: SpecificationOrigin,
    registry: ConceptRegistry,
    source_document_id: str,
    source_text: str,
    definitions: Iterable[LocalDefinition] = (),
    applicability: ApplicabilitySpec | None = None,
) -> CovenantSpecification:
    if isinstance(threshold, float) or not threshold.is_finite():
        raise ValueError("threshold must be a finite Decimal")
    numeric_anchors = numbers_in(source_text)
    if threshold not in numeric_anchors:
        raise ValueError("covenant threshold is not anchored in its source text")
    if applicability is not None:
        if not applicability.threshold.is_finite():
            raise ValueError("applicability threshold must be finite")
        if applicability.threshold not in numeric_anchors:
            raise ValueError("applicability threshold is not anchored in its source text")

    ordered_definitions = tuple(
        sorted(definitions, key=lambda item: item.definition_id)
    )
    literal_roots = [expression]
    if applicability is not None:
        literal_roots.append(applicability.expression)
    literal_roots.extend(item.expression for item in ordered_definitions)
    for root in literal_roots:
        for literal in expression_literals(root, ordered_definitions):
            if literal.value not in numeric_anchors:
                raise ValueError(
                    f"literal {literal.value} is not anchored in the source text"
                )
    validate_expression_contract(
        expression,
        ordered_definitions,
        registry,
        expected_unit=unit,
    )
    if applicability is not None:
        validate_expression_contract(
            applicability.expression,
            ordered_definitions,
            registry,
            expected_unit=applicability.unit,
        )

    ordered_coverage = tuple(
        sorted(
            coverage,
            key=lambda item: canonical_hash(item.model_dump(mode="python")),
        )
    )
    if not ordered_coverage:
        raise ValueError("covenant specification requires source-span coverage")
    if any(
        getattr(item.source_ref, "document_id", source_document_id)
        != source_document_id
        for item in ordered_coverage
    ):
        raise ValueError("clause coverage points outside its source document")
    payload = {
        "schema": "covenant_specification/v1",
        "clause": clause,
        "expression": expression.model_dump(mode="python"),
        "comparator": comparator,
        "threshold": threshold,
        "unit": unit,
        "period_start": period_start,
        "period_end": period_end,
        "definitions": [item.model_dump(mode="python") for item in ordered_definitions],
        "applicability": (
            applicability.model_dump(mode="python")
            if applicability is not None
            else None
        ),
        "coverage": [item.model_dump(mode="python") for item in ordered_coverage],
        "origin": origin,
        "registry_sha256": registry.registry_sha256,
        "source_document_id": source_document_id,
    }
    return CovenantSpecification(
        specification_id=canonical_hash(payload),
        clause=clause,
        expression=expression,
        comparator=comparator,
        threshold=threshold,
        unit=unit,
        period_start=period_start,
        period_end=period_end,
        definitions=ordered_definitions,
        applicability=applicability,
        coverage=ordered_coverage,
        origin=origin,
        registry_sha256=registry.registry_sha256,
        source_document_id=source_document_id,
    )


def specification_from_covenant(
    covenant: Covenant,
    source_document: DocumentSource,
    registry: ConceptRegistry,
    *,
    origin: SpecificationOrigin = SpecificationOrigin.DETERMINISTIC,
) -> CovenantSpecification:
    references = references_for_terms((source_document,), (covenant.clause,))
    references = references or all_span_references(source_document)
    coverage = tuple(
        ClauseCoverage(
            source_ref=reference,
            disposition=CoverageDisposition.COVERED,
            reason="compiled_clause",
        )
        for reference in references
    )
    applicability = None
    if covenant.applicability is not None:
        applicability = ApplicabilitySpec(
            expression=_from_legacy(covenant.applicability.expression),
            comparator=covenant.applicability.comparator,
            threshold=covenant.applicability.threshold,
            unit=RuntimeUnit.MONEY,
        )
    return make_specification(
        clause=covenant.clause,
        expression=_from_legacy(covenant.expression),
        comparator=covenant.comparator,
        threshold=covenant.threshold,
        unit=RuntimeUnit.NUMBER if covenant.unit is Unit.RATIO else RuntimeUnit.MONEY,
        period_start=date.fromisoformat(covenant.period_start),
        period_end=date.fromisoformat(covenant.period_end),
        coverage=coverage,
        origin=origin,
        registry=registry,
        source_document_id=source_document.document_id,
        source_text=covenant.source_text,
        applicability=applicability,
    )


def _from_legacy(expression: LegacyExpression) -> Expression:
    if isinstance(expression, MetricLeaf):
        return InputExpr(
            concept_id=expression.metric.value,
            scope=(
                EntityScope.GROUP
                if expression.scope is Scope.GROUP
                else EntityScope.BORROWER
            ),
            period=QueryPeriod(expression.period.value),
        )
    if isinstance(expression, Ebitda):
        scope = (
            EntityScope.GROUP
            if expression.scope is Scope.GROUP
            else EntityScope.BORROWER
        )
        base: Expression = SubtractExpr(
            minuend=InputExpr(concept_id="revenue", scope=scope),
            subtrahend=InputExpr(concept_id="operating_expenses", scope=scope),
        )
        if expression.adjusted:
            return AddExpr(
                operands=(
                    base,
                    InputExpr(concept_id="covenant.one_off_addbacks", scope=scope),
                )
            )
        return base
    if isinstance(expression, Add):
        return AddExpr(operands=tuple(_from_legacy(item) for item in expression.operands))
    if isinstance(expression, Subtract):
        return SubtractExpr(
            minuend=_from_legacy(expression.minuend),
            subtrahend=_from_legacy(expression.subtrahend),
        )
    if isinstance(expression, Ratio):
        return DivideExpr(
            numerator=_from_legacy(expression.numerator),
            denominator=_from_legacy(expression.denominator),
        )
    if isinstance(expression, Max):
        return MaxExpr(operands=tuple(_from_legacy(item) for item in expression.operands))
    raise TypeError(f"unsupported legacy expression {type(expression).__name__}")
