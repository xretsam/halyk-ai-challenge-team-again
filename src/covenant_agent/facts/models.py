"""P2 typed facts and immutable adjustment events."""

from __future__ import annotations

import re
from datetime import date
from decimal import Decimal
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.models import SourceReference

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
_CONCEPT_ID = re.compile(r"^[a-z][a-z0-9]*(?:[._][a-z0-9]+)*$")


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ValueType(StrEnum):
    MONEY = "money"
    RATIO = "ratio"
    PERCENTAGE = "percentage"
    COUNT = "count"
    BOOLEAN = "boolean"
    DATE = "date"
    TEXT = "text"


class TemporalType(StrEnum):
    INSTANT = "instant"
    DURATION = "duration"
    ATEMPORAL = "atemporal"


class SignSemantics(StrEnum):
    SIGNED = "signed"
    INFLOW_POSITIVE = "inflow_positive"
    OUTFLOW_POSITIVE = "outflow_positive"
    NON_NEGATIVE = "non_negative"
    NOT_APPLICABLE = "not_applicable"


class Aggregation(StrEnum):
    SUM = "sum"
    MAX = "max"
    MIN = "min"
    LAST = "last"
    NONE = "none"


class EntityScope(StrEnum):
    BORROWER = "borrower"
    GROUP = "group"
    COUNTERPARTY = "counterparty"


class RequiredDimension(StrEnum):
    ENTITY = "entity"
    PERIOD = "period"
    AS_OF = "as_of"
    COUNTERPARTY = "counterparty"
    TRANSACTION = "transaction"


class ValidationState(StrEnum):
    VALIDATED = "validated"
    PROVISIONAL = "provisional"
    REJECTED = "rejected"
    CONFLICTED = "conflicted"
    UNSUPPORTED = "unsupported"


class FactPresence(StrEnum):
    OBSERVED = "observed"
    VERIFIED_ZERO = "verified_zero"
    MISSING = "missing"


def _reject_float(value: object) -> object:
    if isinstance(value, float):
        raise ValueError("binary floats cannot cross the typed fact boundary")
    return value


class MoneyValue(_FrozenModel):
    kind: Literal["money"] = "money"
    amount: Decimal
    currency: str

    @field_validator("amount", mode="before")
    @classmethod
    def _money_must_not_be_float(cls, value: object) -> object:
        return _reject_float(value)

    @field_validator("amount")
    @classmethod
    def _money_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("money amount must be finite")
        return value

    @field_validator("currency")
    @classmethod
    def _currency_must_be_iso_like(cls, value: str) -> str:
        normalized = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", normalized):
            raise ValueError("currency must be a three-letter code")
        return normalized


class DecimalValue(_FrozenModel):
    kind: Literal["ratio", "percentage"]
    value: Decimal

    @field_validator("value", mode="before")
    @classmethod
    def _decimal_must_not_be_float(cls, value: object) -> object:
        return _reject_float(value)

    @field_validator("value")
    @classmethod
    def _decimal_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("decimal fact value must be finite")
        return value


class CountValue(_FrozenModel):
    kind: Literal["count"] = "count"
    value: int

    @field_validator("value", mode="before")
    @classmethod
    def _count_must_be_an_integer_input(cls, value: object) -> object:
        if isinstance(value, (bool, float)):
            raise ValueError("count facts require an integer, never a binary float")
        return value


class BooleanValue(_FrozenModel):
    kind: Literal["boolean"] = "boolean"
    value: bool


class DateValue(_FrozenModel):
    kind: Literal["date"] = "date"
    value: date


class TextValue(_FrozenModel):
    kind: Literal["text"] = "text"
    value: str


TypedValue = Annotated[
    MoneyValue | DecimalValue | CountValue | BooleanValue | DateValue | TextValue,
    Field(discriminator="kind"),
]


class FactDimensions(_FrozenModel):
    entity_id: str | None = None
    scenario_id: str | None = None
    entity_scope: EntityScope = EntityScope.BORROWER
    period_start: date | None = None
    period_end: date | None = None
    as_of: date | None = None
    counterparty: str | None = None
    transaction_id: str | None = None

    @model_validator(mode="after")
    def _period_must_be_complete_and_ordered(self) -> "FactDimensions":
        if (self.period_start is None) != (self.period_end is None):
            raise ValueError("period_start and period_end must be supplied together")
        if (
            self.period_start is not None
            and self.period_end is not None
            and self.period_end < self.period_start
        ):
            raise ValueError("fact period end precedes its start")
        return self


class ConceptDefinition(_FrozenModel):
    concept_id: str
    version: str
    value_type: ValueType
    temporal_type: TemporalType
    sign_semantics: SignSemantics
    aggregation: Aggregation
    required_dimensions: tuple[RequiredDimension, ...] = ()
    allowed_scopes: tuple[EntityScope, ...] = (EntityScope.BORROWER,)
    description: str = ""

    @field_validator("concept_id")
    @classmethod
    def _concept_id_must_be_semantic(cls, value: str) -> str:
        if not _CONCEPT_ID.fullmatch(value):
            raise ValueError("invalid semantic concept id")
        return value


class ConceptRegistry(_FrozenModel):
    version: str
    registry_sha256: Sha256
    concepts: tuple[ConceptDefinition, ...]

    @model_validator(mode="after")
    def _registry_identity_must_match(self) -> "ConceptRegistry":
        concept_ids = [concept.concept_id for concept in self.concepts]
        if len(concept_ids) != len(set(concept_ids)):
            raise ValueError("concept registry contains duplicate ids")
        if concept_ids != sorted(concept_ids):
            raise ValueError("concept registry must use deterministic concept ordering")
        expected = canonical_hash(
            {
                "schema": "concept_registry/v1",
                "version": self.version,
                "concepts": [
                    concept.model_dump(mode="python")
                    for concept in sorted(
                        self.concepts, key=lambda item: item.concept_id
                    )
                ],
            }
        )
        if self.registry_sha256 != expected:
            raise ValueError("concept registry hash does not match its definitions")
        return self

    def get(self, concept_id: str) -> ConceptDefinition | None:
        return next(
            (concept for concept in self.concepts if concept.concept_id == concept_id),
            None,
        )


class FactRecord(_FrozenModel):
    fact_id: Sha256
    concept_id: str
    value: TypedValue | None
    presence: FactPresence
    dimensions: FactDimensions
    source_refs: tuple[SourceReference, ...] = ()
    validation_state: ValidationState
    extractor: str

    @model_validator(mode="after")
    def _fact_identity_and_presence_must_match(self) -> "FactRecord":
        if self.presence is FactPresence.MISSING:
            if self.value is not None:
                raise ValueError("missing fact cannot carry a value")
        elif self.value is None:
            raise ValueError("observed fact must carry a typed value")

        numeric_zero = _is_numeric_zero(self.value)
        if self.presence is FactPresence.VERIFIED_ZERO and not numeric_zero:
            raise ValueError("verified-zero fact must carry an exact numeric zero")
        if self.presence is FactPresence.OBSERVED and numeric_zero:
            raise ValueError("numeric zero must be represented as VERIFIED_ZERO")
        if (
            self.validation_state is ValidationState.VALIDATED
            and self.presence is not FactPresence.MISSING
            and not self.source_refs
        ):
            raise ValueError("validated facts require canonical source provenance")

        expected = canonical_hash(
            {
                "schema": "typed_fact/v1",
                "concept_id": self.concept_id,
                "value": self.value.model_dump(mode="python") if self.value else None,
                "presence": self.presence,
                "dimensions": self.dimensions.model_dump(mode="python"),
                "source_refs": [
                    reference.model_dump(mode="python")
                    for reference in self.source_refs
                ],
                "validation_state": self.validation_state,
                "extractor": self.extractor,
            }
        )
        if self.fact_id != expected:
            raise ValueError("fact ID does not match its typed value and provenance")
        return self


class FactSnapshot(_FrozenModel):
    snapshot_id: Sha256
    source_snapshot_sha256: Sha256
    registry: ConceptRegistry
    facts: tuple[FactRecord, ...]

    @model_validator(mode="after")
    def _snapshot_must_be_typed_and_deterministic(self) -> "FactSnapshot":
        fact_ids = [fact.fact_id for fact in self.facts]
        if len(fact_ids) != len(set(fact_ids)):
            raise ValueError("fact snapshot contains duplicate fact IDs")
        if fact_ids != sorted(fact_ids):
            raise ValueError("fact snapshot must use deterministic fact ordering")
        for fact in self.facts:
            concept = self.registry.get(fact.concept_id)
            if concept is None:
                raise ValueError(f"fact uses unregistered concept {fact.concept_id!r}")
            _validate_fact_against_concept(fact, concept)
        expected = canonical_hash(
            {
                "schema": "fact_snapshot/v1",
                "source_snapshot_sha256": self.source_snapshot_sha256,
                "registry_sha256": self.registry.registry_sha256,
                "facts": sorted(fact_ids),
            }
        )
        if self.snapshot_id != expected:
            raise ValueError("fact snapshot hash does not match its facts")
        return self


class AdjustmentKind(StrEnum):
    RECLASSIFICATION = "reclassification"
    OFF_LEDGER_AMOUNT = "off_ledger_amount"
    RESOLVED_LEDGER_AMOUNT = "resolved_ledger_amount"
    FX_SETTLEMENT = "fx_settlement"
    PERIOD_REASSIGNMENT = "period_reassignment"
    ONE_OFF_ITEM = "one_off_item"
    ONE_OFF_FLOOR = "one_off_floor"


class AdjustmentEvent(_FrozenModel):
    event_id: Sha256
    kind: AdjustmentKind
    account_id: str
    source_refs: tuple[SourceReference, ...]
    validation_state: ValidationState = ValidationState.VALIDATED
    target_txn_id: str | None = None
    counterparty: str | None = None
    amount: Decimal | None = None
    currency: str | None = None
    is_outflow: bool | None = None
    from_concept_id: str | None = None
    to_concept_id: str | None = None
    foreign_amount: Decimal | None = None
    foreign_currency: str | None = None
    usd_amount: Decimal | None = None
    service_period_start: date | None = None
    service_period_end: date | None = None

    @field_validator("amount", "foreign_amount", "usd_amount", mode="before")
    @classmethod
    def _event_decimals_must_not_be_float(cls, value: object) -> object:
        return _reject_float(value)

    @field_validator("amount", "foreign_amount", "usd_amount")
    @classmethod
    def _event_decimals_must_be_finite(cls, value: Decimal | None) -> Decimal | None:
        if value is not None and not value.is_finite():
            raise ValueError("adjustment amounts must be finite")
        return value

    @field_validator("currency", "foreign_currency")
    @classmethod
    def _event_currencies_must_be_iso_like(cls, value: str | None) -> str | None:
        if value is None:
            return None
        normalized = value.strip().upper()
        if not re.fullmatch(r"[A-Z]{3}", normalized):
            raise ValueError("adjustment currency must be a three-letter code")
        return normalized

    @model_validator(mode="after")
    def _event_shape_and_identity_must_match(self) -> "AdjustmentEvent":
        if self.validation_state is ValidationState.VALIDATED and not self.source_refs:
            raise ValueError("validated adjustment event requires source provenance")
        if self.validation_state is ValidationState.VALIDATED:
            _validate_adjustment_shape(self)
        if (self.service_period_start is None) != (self.service_period_end is None):
            raise ValueError("adjustment service period must be complete")
        if (
            self.service_period_start is not None
            and self.service_period_end is not None
            and self.service_period_end < self.service_period_start
        ):
            raise ValueError("adjustment service period end precedes its start")
        payload = self.semantic_payload()
        if self.event_id != canonical_hash(payload):
            raise ValueError("adjustment event ID does not match its semantics")
        return self

    def semantic_payload(self) -> dict[str, object]:
        return adjustment_event_payload(
            kind=self.kind,
            account_id=self.account_id,
            source_refs=self.source_refs,
            validation_state=self.validation_state,
            target_txn_id=self.target_txn_id,
            counterparty=self.counterparty,
            amount=self.amount,
            currency=self.currency,
            is_outflow=self.is_outflow,
            from_concept_id=self.from_concept_id,
            to_concept_id=self.to_concept_id,
            foreign_amount=self.foreign_amount,
            foreign_currency=self.foreign_currency,
            usd_amount=self.usd_amount,
            service_period_start=self.service_period_start,
            service_period_end=self.service_period_end,
        )


class TypedFactBundle(_FrozenModel):
    bundle_id: Sha256
    fact_snapshot: FactSnapshot
    adjustments: tuple[AdjustmentEvent, ...]

    @model_validator(mode="after")
    def _bundle_identity_must_match(self) -> "TypedFactBundle":
        event_ids = [event.event_id for event in self.adjustments]
        if len(event_ids) != len(set(event_ids)):
            raise ValueError("typed fact bundle contains duplicate adjustment events")
        if event_ids != sorted(event_ids):
            raise ValueError("typed fact bundle must use deterministic event ordering")
        for event in self.adjustments:
            for concept_id in (event.from_concept_id, event.to_concept_id):
                if concept_id and self.fact_snapshot.registry.get(concept_id) is None:
                    raise ValueError(
                        f"adjustment uses unregistered concept {concept_id!r}"
                    )
        expected = canonical_hash(
            {
                "schema": "typed_fact_bundle/v1",
                "fact_snapshot": self.fact_snapshot.snapshot_id,
                "adjustments": sorted(event_ids),
            }
        )
        if self.bundle_id != expected:
            raise ValueError("typed fact bundle hash does not match its contents")
        return self


def _is_numeric_zero(value: TypedValue | None) -> bool:
    if isinstance(value, MoneyValue):
        return value.amount == 0
    if isinstance(value, DecimalValue):
        return value.value == 0
    if isinstance(value, CountValue):
        return value.value == 0
    return False


def adjustment_event_payload(
    *,
    kind: AdjustmentKind,
    account_id: str,
    source_refs: tuple[SourceReference, ...],
    validation_state: ValidationState,
    target_txn_id: str | None = None,
    counterparty: str | None = None,
    amount: Decimal | None = None,
    currency: str | None = None,
    is_outflow: bool | None = None,
    from_concept_id: str | None = None,
    to_concept_id: str | None = None,
    foreign_amount: Decimal | None = None,
    foreign_currency: str | None = None,
    usd_amount: Decimal | None = None,
    service_period_start: date | None = None,
    service_period_end: date | None = None,
) -> dict[str, object]:
    return {
        "schema": "adjustment_event/v1",
        "kind": kind,
        "account_id": account_id,
        "validation_state": validation_state,
        "source_refs": [
            reference.model_dump(mode="python") for reference in source_refs
        ],
        "target_txn_id": target_txn_id,
        "counterparty": counterparty,
        "amount": amount,
        "currency": currency,
        "is_outflow": is_outflow,
        "from_concept_id": from_concept_id,
        "to_concept_id": to_concept_id,
        "foreign_amount": foreign_amount,
        "foreign_currency": foreign_currency,
        "usd_amount": usd_amount,
        "service_period_start": service_period_start,
        "service_period_end": service_period_end,
    }


def _value_type(value: TypedValue) -> ValueType:
    return ValueType(value.kind)


def _validate_fact_against_concept(
    fact: FactRecord, concept: ConceptDefinition
) -> None:
    if fact.value is not None and _value_type(fact.value) is not concept.value_type:
        raise ValueError(
            f"fact {fact.fact_id} value type does not match concept {concept.concept_id}"
        )
    dimensions = fact.dimensions
    if dimensions.entity_scope not in concept.allowed_scopes:
        raise ValueError(f"concept {concept.concept_id} does not allow requested scope")
    required = set(concept.required_dimensions)
    if RequiredDimension.ENTITY in required and not dimensions.entity_id:
        raise ValueError(f"concept {concept.concept_id} requires an entity")
    if RequiredDimension.PERIOD in required and dimensions.period_start is None:
        raise ValueError(f"concept {concept.concept_id} requires a duration period")
    if RequiredDimension.AS_OF in required and dimensions.as_of is None:
        raise ValueError(f"concept {concept.concept_id} requires an as-of date")
    if RequiredDimension.COUNTERPARTY in required and not dimensions.counterparty:
        raise ValueError(f"concept {concept.concept_id} requires a counterparty")
    if RequiredDimension.TRANSACTION in required and not dimensions.transaction_id:
        raise ValueError(f"concept {concept.concept_id} requires a transaction")
    if (
        concept.temporal_type is TemporalType.DURATION
        and dimensions.period_start is None
    ):
        raise ValueError(f"duration concept {concept.concept_id} requires a period")
    if concept.temporal_type is TemporalType.INSTANT and dimensions.as_of is None:
        raise ValueError(f"instant concept {concept.concept_id} requires an as-of date")
    numeric = _numeric_value(fact.value)
    if (
        numeric is not None
        and concept.sign_semantics
        in {
            SignSemantics.NON_NEGATIVE,
            SignSemantics.INFLOW_POSITIVE,
            SignSemantics.OUTFLOW_POSITIVE,
        }
        and numeric < 0
    ):
        raise ValueError(
            f"concept {concept.concept_id} requires a non-negative magnitude"
        )


def _numeric_value(value: TypedValue | None) -> Decimal | None:
    if isinstance(value, MoneyValue):
        return value.amount
    if isinstance(value, DecimalValue):
        return value.value
    if isinstance(value, CountValue):
        return Decimal(value.value)
    return None


def _validate_adjustment_shape(event: AdjustmentEvent) -> None:
    for amount in (event.amount, event.foreign_amount, event.usd_amount):
        if amount is not None and amount < 0:
            raise ValueError("validated adjustment amounts are positive magnitudes")
    kind = event.kind
    if kind is AdjustmentKind.RECLASSIFICATION:
        if not (event.target_txn_id or event.counterparty):
            raise ValueError("reclassification requires a transaction or counterparty")
        if not event.to_concept_id or event.amount is None:
            raise ValueError("reclassification requires amount and destination concept")
    elif kind is AdjustmentKind.OFF_LEDGER_AMOUNT:
        if event.amount is None or not event.to_concept_id:
            raise ValueError("off-ledger adjustment requires amount and concept")
    elif kind is AdjustmentKind.RESOLVED_LEDGER_AMOUNT:
        if not event.target_txn_id or event.amount is None or event.is_outflow is None:
            raise ValueError("resolved amount requires transaction, amount, and sign")
    elif kind is AdjustmentKind.FX_SETTLEMENT:
        if not all(
            (
                event.counterparty,
                event.foreign_amount is not None,
                event.foreign_currency,
                event.usd_amount is not None,
            )
        ):
            raise ValueError("FX settlement requires party and both currency amounts")
    elif kind is AdjustmentKind.PERIOD_REASSIGNMENT:
        if not event.target_txn_id:
            raise ValueError("period reassignment requires a transaction")
    elif kind in {AdjustmentKind.ONE_OFF_ITEM, AdjustmentKind.ONE_OFF_FLOOR}:
        if event.amount is None:
            raise ValueError("one-off adjustment requires an amount")
