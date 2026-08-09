"""P5 immutable fact queries, candidate dispositions, and bound plans."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from covenant_agent.covenants.specification import (
    CovenantSpecification,
    QueryPeriod,
    RuntimeUnit,
    expression_inputs,
)
from covenant_agent.facts.models import Aggregation, EntityScope
from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.models import SourceReference

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class BindingState(StrEnum):
    BOUND = "bound"
    MISSING = "missing"
    AMBIGUOUS = "ambiguous"
    CONFLICTED = "conflicted"
    UNSUPPORTED = "unsupported"


class CandidateDispositionKind(StrEnum):
    INCLUDED = "included"
    EXCLUDED = "excluded"
    UNRESOLVED = "unresolved"


class FactQuery(_FrozenModel):
    query_id: Sha256
    concept_id: str
    scope: EntityScope
    query_period: QueryPeriod
    period_start: date
    period_end: date
    aggregation: Aggregation
    unit: RuntimeUnit
    currency: str | None = None

    @model_validator(mode="after")
    def _query_identity_must_match(self) -> "FactQuery":
        expected = canonical_hash(self.semantic_payload())
        if self.query_id != expected:
            raise ValueError("fact-query ID does not match its semantics")
        if self.unit is RuntimeUnit.MONEY and self.currency is None:
            raise ValueError("money query requires a currency")
        if self.unit is not RuntimeUnit.MONEY and self.currency is not None:
            raise ValueError("non-money query cannot carry a currency")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "fact_query/v1",
            "concept_id": self.concept_id,
            "scope": self.scope,
            "query_period": self.query_period,
            "period_start": self.period_start,
            "period_end": self.period_end,
            "aggregation": self.aggregation,
            "unit": self.unit,
            "currency": self.currency,
        }


class CandidateDisposition(_FrozenModel):
    candidate_id: str
    disposition: CandidateDispositionKind
    reason: str
    contribution: Decimal | None = None
    possible_min: Decimal | None = None
    possible_max: Decimal | None = None
    source_refs: tuple[SourceReference, ...] = ()

    @field_validator("contribution", "possible_min", "possible_max", mode="before")
    @classmethod
    def _numbers_must_not_be_float(cls, value: object) -> object:
        if isinstance(value, float):
            raise ValueError("binary floats cannot enter candidate dispositions")
        return value

    @field_validator("contribution", "possible_min", "possible_max")
    @classmethod
    def _numbers_must_be_finite(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("candidate values must be finite")
        return value


class InputBinding(_FrozenModel):
    binding_id: Sha256
    query: FactQuery
    state: BindingState
    value: Decimal | None
    included_assertion_ids: tuple[str, ...]
    excluded_assertion_ids: tuple[str, ...]
    authority_decision_ids: tuple[Sha256, ...]
    candidates: tuple[CandidateDisposition, ...]
    possible_min: Decimal | None
    possible_max: Decimal | None

    @field_validator("value", "possible_min", "possible_max", mode="before")
    @classmethod
    def _values_must_not_be_float(cls, value: object) -> object:
        if isinstance(value, float):
            raise ValueError("binary floats cannot enter input bindings")
        return value

    @field_validator("value", "possible_min", "possible_max")
    @classmethod
    def _values_must_be_finite(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("binding values must be finite")
        return value

    @model_validator(mode="after")
    def _binding_identity_and_state_must_match(self) -> "InputBinding":
        if self.state is BindingState.BOUND and self.value is None:
            raise ValueError("bound input requires a value")
        if self.state is not BindingState.BOUND and self.value is not None:
            raise ValueError("unresolved input cannot carry a point value")
        if (
            self.possible_min is not None
            and self.possible_max is not None
            and self.possible_max < self.possible_min
        ):
            raise ValueError("binding interval maximum precedes minimum")
        if self.state is BindingState.BOUND and (
            self.possible_min != self.value or self.possible_max != self.value
        ):
            raise ValueError("bound input must carry an exact interval")
        expected = canonical_hash(self.semantic_payload())
        if self.binding_id != expected:
            raise ValueError("binding ID does not match its semantics")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "input_binding/v1",
            "query": self.query.model_dump(mode="python"),
            "state": self.state,
            "value": self.value,
            "included_assertion_ids": self.included_assertion_ids,
            "excluded_assertion_ids": self.excluded_assertion_ids,
            "authority_decision_ids": self.authority_decision_ids,
            "candidates": [
                item.model_dump(mode="python") for item in self.candidates
            ],
            "possible_min": self.possible_min,
            "possible_max": self.possible_max,
        }


class BindingSnapshot(_FrozenModel):
    binding_snapshot_id: Sha256
    source_snapshot_sha256: Sha256
    fact_bundle_id: Sha256
    claim_resolution_id: Sha256
    bindings: tuple[InputBinding, ...]

    @model_validator(mode="after")
    def _snapshot_identity_must_match(self) -> "BindingSnapshot":
        query_ids = [item.query.query_id for item in self.bindings]
        if len(query_ids) != len(set(query_ids)):
            raise ValueError("binding snapshot contains duplicate queries")
        if query_ids != sorted(query_ids):
            raise ValueError("bindings must use deterministic query order")
        expected = canonical_hash(self.semantic_payload())
        if self.binding_snapshot_id != expected:
            raise ValueError("binding snapshot ID does not match its contents")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "binding_snapshot/v1",
            "source_snapshot_sha256": self.source_snapshot_sha256,
            "fact_bundle_id": self.fact_bundle_id,
            "claim_resolution_id": self.claim_resolution_id,
            "bindings": [item.binding_id for item in self.bindings],
        }

    def for_query(self, query_id: str) -> InputBinding | None:
        return next(
            (item for item in self.bindings if item.query.query_id == query_id),
            None,
        )


class BoundExecutionPlan(_FrozenModel):
    plan_id: Sha256
    specification: CovenantSpecification
    binding_snapshot: BindingSnapshot

    @model_validator(mode="after")
    def _plan_identity_and_completeness_must_match(self) -> "BoundExecutionPlan":
        # Query IDs include period, aggregation and unit, so compare concepts
        # here and let the runtime validate the complete typed query contract.
        bound_inputs = {
            (
                item.query.concept_id,
                item.query.scope,
                item.query.query_period,
            )
            for item in self.binding_snapshot.bindings
        }
        required_inputs = {
            (item.concept_id, item.scope, item.period)
            for root in (
                self.specification.expression,
                *(
                    (self.specification.applicability.expression,)
                    if self.specification.applicability is not None
                    else ()
                ),
            )
            for item in expression_inputs(root, self.specification.definitions)
        }
        if bound_inputs != required_inputs:
            raise ValueError("execution plan does not bind every specification input")
        expected = canonical_hash(
            {
                "schema": "bound_execution_plan/v1",
                "specification_id": self.specification.specification_id,
                "binding_snapshot_id": self.binding_snapshot.binding_snapshot_id,
            }
        )
        if self.plan_id != expected:
            raise ValueError("execution-plan ID does not match its inputs")
        return self
