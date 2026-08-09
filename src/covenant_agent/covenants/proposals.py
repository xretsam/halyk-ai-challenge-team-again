"""Validation boundary for model-proposed generic covenant specifications."""

from __future__ import annotations

from datetime import date
from decimal import Decimal, InvalidOperation

from pydantic import TypeAdapter, ValidationError

from covenant_agent.covenants.ast import Comparator
from covenant_agent.covenants.specification import (
    ApplicabilitySpec,
    ClauseCoverage,
    CovenantSpecification,
    CoverageDisposition,
    Expression,
    LocalDefinition,
    RuntimeUnit,
    SpecificationOrigin,
    make_specification,
)
from covenant_agent.facts.models import ConceptRegistry
from covenant_agent.sources.location import all_span_references, references_for_terms
from covenant_agent.sources.models import DocumentSource

_EXPRESSION = TypeAdapter(Expression)
_ALLOWED_FIELDS = {
    "unsupported",
    "comparator",
    "threshold",
    "unit",
    "expression",
    "definitions",
    "applicability",
}


class ProposalRejected(ValueError):
    pass


def build_specification_proposal(
    proposal: object,
    *,
    clause: str,
    clause_text: str,
    period_start: date,
    period_end: date,
    source_document: DocumentSource,
    registry: ConceptRegistry,
) -> CovenantSpecification:
    """Validate untrusted JSON into the same source-bound P4 contract."""

    if not isinstance(proposal, dict):
        raise ProposalRejected("proposal is not an object")
    unknown = set(proposal) - _ALLOWED_FIELDS
    if unknown:
        raise ProposalRejected(f"proposal contains unknown fields: {sorted(unknown)}")
    if proposal.get("unsupported") is True:
        raise ProposalRejected("model reported the clause as unsupported")
    try:
        comparator = Comparator(proposal.get("comparator"))
        unit = _unit(proposal.get("unit"))
        threshold = _decimal(proposal.get("threshold"), "threshold")
        expression = _EXPRESSION.validate_python(proposal.get("expression"))
        definitions = tuple(
            LocalDefinition.model_validate(item)
            for item in proposal.get("definitions", ())
        )
        applicability = _applicability(proposal.get("applicability"))
    except (TypeError, ValueError, ValidationError) as exc:
        raise ProposalRejected(f"invalid semantic proposal: {exc}") from exc

    references = references_for_terms((source_document,), (clause,))
    references = references or all_span_references(source_document)
    if not references:
        raise ProposalRejected("clause proposal has no canonical source span")
    coverage = tuple(
        ClauseCoverage(
            source_ref=reference,
            disposition=CoverageDisposition.COVERED,
            reason="validated_model_semantic_proposal",
        )
        for reference in references
    )
    try:
        return make_specification(
            clause=clause,
            expression=expression,
            comparator=comparator,
            threshold=threshold,
            unit=unit,
            period_start=period_start,
            period_end=period_end,
            coverage=coverage,
            origin=SpecificationOrigin.MODEL_PROPOSAL,
            registry=registry,
            source_document_id=source_document.document_id,
            source_text=clause_text,
            definitions=definitions,
            applicability=applicability,
        )
    except ValueError as exc:
        raise ProposalRejected(str(exc)) from exc


def _decimal(value: object, field: str) -> Decimal:
    if isinstance(value, (bool, float)) or not isinstance(value, (str, int, Decimal)):
        raise ProposalRejected(f"{field} must be an exact decimal string")
    try:
        result = value if isinstance(value, Decimal) else Decimal(str(value))
    except InvalidOperation as exc:
        raise ProposalRejected(f"{field} is not numeric") from exc
    if not result.is_finite():
        raise ProposalRejected(f"{field} must be finite")
    return result


def _unit(value: object) -> RuntimeUnit:
    aliases = {"USD": RuntimeUnit.MONEY, "ratio": RuntimeUnit.NUMBER}
    if value in aliases:
        return aliases[value]
    try:
        return RuntimeUnit(value)
    except (TypeError, ValueError) as exc:
        raise ProposalRejected(f"unknown runtime unit {value!r}") from exc


def _applicability(value: object) -> ApplicabilitySpec | None:
    if value is None:
        return None
    if not isinstance(value, dict) or set(value) != {
        "expression",
        "comparator",
        "threshold",
        "unit",
    }:
        raise ProposalRejected("applicability has an invalid shape")
    return ApplicabilitySpec(
        expression=_EXPRESSION.validate_python(value["expression"]),
        comparator=Comparator(value["comparator"]),
        threshold=_decimal(value["threshold"], "applicability threshold"),
        unit=_unit(value["unit"]),
    )
