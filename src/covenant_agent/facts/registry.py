"""Versioned primitive concept registry.

Adding a concept changes registry data, not evaluator code. Covenant-local
measures remain expression definitions over these primitives.
"""

from __future__ import annotations

from collections.abc import Iterable

from covenant_agent.facts.models import (
    Aggregation,
    ConceptDefinition,
    ConceptRegistry,
    EntityScope,
    RequiredDimension,
    SignSemantics,
    TemporalType,
    ValueType,
)
from covenant_agent.ledger.metrics import INFLOW_METRICS, Metric
from covenant_agent.sources.hashing import canonical_hash

REGISTRY_VERSION = "1"


def build_registry(
    concepts: Iterable[ConceptDefinition], *, version: str = REGISTRY_VERSION
) -> ConceptRegistry:
    ordered = tuple(sorted(concepts, key=lambda item: item.concept_id))
    registry_sha256 = canonical_hash(
        {
            "schema": "concept_registry/v1",
            "version": version,
            "concepts": [concept.model_dump(mode="python") for concept in ordered],
        }
    )
    return ConceptRegistry(
        version=version,
        registry_sha256=registry_sha256,
        concepts=ordered,
    )


def _metric_concept(metric: Metric) -> ConceptDefinition:
    scopes = (
        (EntityScope.BORROWER, EntityScope.GROUP)
        if metric is Metric.CAPITAL_EXPENDITURES
        else (EntityScope.BORROWER,)
    )
    return ConceptDefinition(
        concept_id=metric.value,
        version="1",
        value_type=ValueType.MONEY,
        temporal_type=TemporalType.DURATION,
        sign_semantics=(
            SignSemantics.INFLOW_POSITIVE
            if metric in INFLOW_METRICS
            else SignSemantics.OUTFLOW_POSITIVE
        ),
        aggregation=Aggregation.SUM,
        required_dimensions=(
            RequiredDimension.ENTITY,
            RequiredDimension.PERIOD,
            RequiredDimension.TRANSACTION,
        ),
        allowed_scopes=scopes,
        description=f"Compatibility primitive for ledger metric {metric.value}.",
    )


_NON_METRIC_CONCEPTS = (
    ConceptDefinition(
        concept_id="covenant.one_off_addbacks",
        version="1",
        value_type=ValueType.MONEY,
        temporal_type=TemporalType.DURATION,
        sign_semantics=SignSemantics.NON_NEGATIVE,
        aggregation=Aggregation.SUM,
        required_dimensions=(
            RequiredDimension.ENTITY,
            RequiredDimension.PERIOD,
        ),
        description="Material one-off operating-cost addbacks for adjusted EBITDA.",
    ),
    ConceptDefinition(
        concept_id="party.related",
        version="1",
        value_type=ValueType.BOOLEAN,
        temporal_type=TemporalType.ATEMPORAL,
        sign_semantics=SignSemantics.NOT_APPLICABLE,
        aggregation=Aggregation.NONE,
        required_dimensions=(
            RequiredDimension.ENTITY,
            RequiredDimension.COUNTERPARTY,
        ),
        description="Counterparty is a related party under the governing KYC source.",
    ),
    ConceptDefinition(
        concept_id="party.unrestricted_subsidiary",
        version="1",
        value_type=ValueType.BOOLEAN,
        temporal_type=TemporalType.ATEMPORAL,
        sign_semantics=SignSemantics.NOT_APPLICABLE,
        aggregation=Aggregation.NONE,
        required_dimensions=(
            RequiredDimension.ENTITY,
            RequiredDimension.COUNTERPARTY,
        ),
        description="Counterparty is an unrestricted subsidiary under the governing KYC source.",
    ),
)

_DEFAULT_REGISTRY = build_registry(
    (*(_metric_concept(metric) for metric in Metric), *_NON_METRIC_CONCEPTS)
)


def default_registry() -> ConceptRegistry:
    return _DEFAULT_REGISTRY
