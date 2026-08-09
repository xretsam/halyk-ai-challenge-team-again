"""P6 calculation result, issue, and execution-trace contracts."""

from __future__ import annotations

from decimal import Decimal
from enum import StrEnum
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from covenant_agent.covenants.specification import RuntimeUnit
from covenant_agent.sources.hashing import canonical_hash

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class CalculationState(StrEnum):
    CALCULATED = "calculated"
    REVIEW_REQUIRED = "review_required"
    UNRESOLVED = "unresolved"
    ERROR = "error"


class RuntimeIssue(_FrozenModel):
    code: str
    message: str
    node_id: str | None = None
    query_id: str | None = None


class TraceNode(_FrozenModel):
    node_id: Sha256
    operation: str
    unit: RuntimeUnit
    value: Decimal | bool
    dependencies: tuple[Sha256, ...] = ()

    @field_validator("value", mode="before")
    @classmethod
    def _trace_values_must_not_be_float(cls, value: object) -> object:
        if isinstance(value, float):
            raise ValueError("binary floats cannot enter calculation traces")
        return value


class CalculationResult(_FrozenModel):
    result_id: Sha256
    plan_id: Sha256
    state: CalculationState
    raw: Decimal | None = None
    reported: Decimal | None = None
    compliant: bool | None = None
    applicable: bool | None = None
    used_raw_basis: bool = False
    trace: tuple[TraceNode, ...] = ()
    issues: tuple[RuntimeIssue, ...] = ()

    @field_validator("raw", "reported", mode="before")
    @classmethod
    def _results_must_not_be_float(cls, value: object) -> object:
        if isinstance(value, float):
            raise ValueError("binary floats cannot enter calculation results")
        return value

    @model_validator(mode="after")
    def _result_state_and_identity_must_match(self) -> "CalculationResult":
        calculated = self.state is CalculationState.CALCULATED
        if calculated and (
            self.raw is None
            or self.reported is None
            or self.compliant is None
            or self.applicable is None
        ):
            raise ValueError("calculated result requires values and decisions")
        if not calculated and self.compliant is not None:
            raise ValueError("unresolved result cannot carry a compliance decision")
        expected = canonical_hash(self.semantic_payload())
        if self.result_id != expected:
            raise ValueError("calculation result ID does not match its contents")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return {
            "schema": "calculation_result/v1",
            "plan_id": self.plan_id,
            "state": self.state,
            "raw": self.raw,
            "reported": self.reported,
            "compliant": self.compliant,
            "applicable": self.applicable,
            "used_raw_basis": self.used_raw_basis,
            "trace": [item.model_dump(mode="python") for item in self.trace],
            "issues": [item.model_dump(mode="python") for item in self.issues],
        }
