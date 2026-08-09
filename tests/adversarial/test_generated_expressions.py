"""P9 grammar-generated formulas exercise every closed runtime operation."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from covenant_agent.binding.models import BindingSnapshot, BoundExecutionPlan
from covenant_agent.covenants.ast import Comparator
from covenant_agent.covenants.specification import (
    AbsoluteExpr,
    AddExpr,
    ClauseCoverage,
    CompareExpr,
    ConditionalExpr,
    DivideExpr,
    LiteralExpr,
    MaxExpr,
    MinExpr,
    MultiplyExpr,
    RuntimeUnit,
    SpecificationOrigin,
    SubtractExpr,
    SumExpr,
    make_specification,
)
from covenant_agent.facts.registry import default_registry
from covenant_agent.runtime.evaluator import execute_plan
from covenant_agent.runtime.models import CalculationState
from covenant_agent.sources.builders import document_with_text_pages
from covenant_agent.sources.hashing import canonical_hash, sha256_text
from covenant_agent.sources.location import all_span_references
from covenant_agent.sources.models import DocumentSource, ExtractionMethod


def _literal(value: str, unit: RuntimeUnit = RuntimeUnit.MONEY) -> LiteralExpr:
    return LiteralExpr(value=Decimal(value), unit=unit)


CASES = (
    (AddExpr(operands=(_literal("2"), _literal("3"))), RuntimeUnit.MONEY, "5"),
    (
        SubtractExpr(minuend=_literal("5"), subtrahend=_literal("2")),
        RuntimeUnit.MONEY,
        "3",
    ),
    (
        MultiplyExpr(left=_literal("3"), right=_literal("2", RuntimeUnit.NUMBER)),
        RuntimeUnit.MONEY,
        "6",
    ),
    (
        DivideExpr(numerator=_literal("6"), denominator=_literal("3")),
        RuntimeUnit.NUMBER,
        "2",
    ),
    (MinExpr(operands=(_literal("2"), _literal("3"))), RuntimeUnit.MONEY, "2"),
    (MaxExpr(operands=(_literal("2"), _literal("3"))), RuntimeUnit.MONEY, "3"),
    (AbsoluteExpr(operand=_literal("-3")), RuntimeUnit.MONEY, "3"),
    (SumExpr(operands=(_literal("2"), _literal("3"))), RuntimeUnit.MONEY, "5"),
    (
        ConditionalExpr(
            condition=CompareExpr(
                left=_literal("2", RuntimeUnit.NUMBER),
                comparator=Comparator.LT,
                right=_literal("3", RuntimeUnit.NUMBER),
            ),
            when_true=_literal("7"),
            when_false=_literal("9"),
        ),
        RuntimeUnit.MONEY,
        "7",
    ),
)


def _plan(expression, unit: RuntimeUnit) -> BoundExecutionPlan:
    text = (
        "Threshold 100. Constant 2. Constant 3. Constant 5. "
        "Constant 6. Constant -3. Constant 7. Constant 9."
    )
    identity = sha256_text(text)
    source = document_with_text_pages(
        DocumentSource(
            document_id=identity,
            content_sha256=identity,
            relative_paths=("generated.pdf",),
            byte_size=len(text.encode()),
        ),
        (text,),
        ExtractionMethod.NATIVE_TEXT,
    )
    specification = make_specification(
        clause="6.1",
        expression=expression,
        comparator=Comparator.LE,
        threshold=Decimal("100"),
        unit=unit,
        period_start=date(2025, 1, 1),
        period_end=date(2025, 12, 31),
        coverage=tuple(
            ClauseCoverage(
                source_ref=reference,
                disposition="covered",
                reason="generated_expression",
            )
            for reference in all_span_references(source)
        ),
        origin=SpecificationOrigin.DETERMINISTIC,
        registry=default_registry(),
        source_document_id=source.document_id,
        source_text=text,
    )
    snapshot_payload = {
        "schema": "binding_snapshot/v1",
        "source_snapshot_sha256": "a" * 64,
        "fact_bundle_id": "b" * 64,
        "claim_resolution_id": "c" * 64,
        "bindings": [],
    }
    snapshot = BindingSnapshot(
        binding_snapshot_id=canonical_hash(snapshot_payload),
        source_snapshot_sha256="a" * 64,
        fact_bundle_id="b" * 64,
        claim_resolution_id="c" * 64,
        bindings=(),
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


@pytest.mark.parametrize("expression,unit,expected", CASES)
def test_generated_closed_expression(expression, unit, expected):
    first = execute_plan(_plan(expression, unit))
    second = execute_plan(_plan(expression, unit))

    assert first.state is CalculationState.CALCULATED
    assert first.raw == Decimal(expected)
    assert first == second
    assert first.model_dump_json() == second.model_dump_json()
