"""P2 typed facts, registry, and immutable adjustment adapters."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from covenant_agent.calc.engine import build_totals
from covenant_agent.documents.facts import (
    DocumentFacts,
    OffLedgerAmount,
    Reclassification,
    ResolvedAmount,
    party_names_match,
)
from covenant_agent.facts.adapters import (
    adapt_legacy_facts,
    legacy_facts_from_bundle,
    make_adjustment_event,
    make_fact_record,
    make_fact_snapshot,
    make_typed_fact_bundle,
)
from covenant_agent.facts.models import (
    Aggregation,
    AdjustmentKind,
    ConceptDefinition,
    CountValue,
    FactDimensions,
    FactPresence,
    MoneyValue,
    SignSemantics,
    TemporalType,
    ValidationState,
    ValueType,
)
from covenant_agent.facts.registry import build_registry, default_registry
from covenant_agent.ledger.metrics import Metric
from covenant_agent.ledger.model import RawTransaction
from covenant_agent.sources.builders import (
    document_with_text_pages,
    load_ledger_source,
)
from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.location import all_span_references
from covenant_agent.sources.models import DocumentSource, ExtractionMethod

HEADER = "txn_id,date,account_id,counterparty,description,amount,currency\n"


def _document(document_hash: str, text: str) -> DocumentSource:
    manifest = DocumentSource(
        document_id=document_hash,
        content_sha256=document_hash,
        relative_paths=("opaque.pdf",),
        byte_size=100,
    )
    return document_with_text_pages(manifest, (text,), ExtractionMethod.OCR_TEXT)


def test_missing_and_verified_zero_are_distinct_and_floats_are_rejected():
    document = _document("a" * 64, "Audited value is exactly zero.")
    references = all_span_references(document)
    dimensions = FactDimensions(entity_id="ACC-1001")

    verified_zero = make_fact_record(
        concept_id="custom.cash",
        value=MoneyValue(amount=Decimal("0"), currency="USD"),
        presence=FactPresence.VERIFIED_ZERO,
        dimensions=dimensions,
        source_refs=references,
        validation_state=ValidationState.VALIDATED,
        extractor="test/v1",
    )
    missing = make_fact_record(
        concept_id="custom.cash",
        value=None,
        presence=FactPresence.MISSING,
        dimensions=dimensions,
        source_refs=(),
        validation_state=ValidationState.PROVISIONAL,
        extractor="test/v1",
    )

    assert verified_zero.value is not None
    assert missing.value is None
    assert verified_zero.fact_id != missing.fact_id
    with pytest.raises(ValidationError, match="VERIFIED_ZERO"):
        make_fact_record(
            concept_id="custom.cash",
            value=MoneyValue(amount=Decimal("0"), currency="USD"),
            presence=FactPresence.OBSERVED,
            dimensions=dimensions,
            source_refs=references,
            validation_state=ValidationState.VALIDATED,
            extractor="test/v1",
        )
    with pytest.raises(ValidationError, match="binary floats"):
        MoneyValue(amount=0.1, currency="USD")

    provisional = make_fact_record(
        concept_id="custom.cash",
        value=MoneyValue(amount=Decimal("0"), currency="USD"),
        presence=FactPresence.VERIFIED_ZERO,
        dimensions=dimensions,
        source_refs=references,
        validation_state=ValidationState.PROVISIONAL,
        extractor="test/v1",
    )
    assert provisional.fact_id != verified_zero.fact_id

    validated_event = make_adjustment_event(
        kind=AdjustmentKind.ONE_OFF_ITEM,
        account_id="ACC-1001",
        source_refs=references,
        validation_state=ValidationState.VALIDATED,
        counterparty="Acme",
        amount=Decimal("10"),
        currency="USD",
    )
    provisional_event = make_adjustment_event(
        kind=AdjustmentKind.ONE_OFF_ITEM,
        account_id="ACC-1001",
        source_refs=references,
        validation_state=ValidationState.PROVISIONAL,
        counterparty="Acme",
        amount=Decimal("10"),
        currency="USD",
    )
    assert provisional_event.event_id != validated_event.event_id


def test_new_registry_concept_requires_no_evaluator_change():
    custom = ConceptDefinition(
        concept_id="custom.employee_count",
        version="1",
        value_type=ValueType.COUNT,
        temporal_type=TemporalType.ATEMPORAL,
        sign_semantics=SignSemantics.NON_NEGATIVE,
        aggregation=Aggregation.NONE,
    )
    registry = build_registry((*default_registry().concepts, custom), version="test")
    document = _document("b" * 64, "Employee count: 12")
    fact = make_fact_record(
        concept_id=custom.concept_id,
        value=CountValue(value=12),
        presence=FactPresence.OBSERVED,
        dimensions=FactDimensions(),
        source_refs=all_span_references(document),
        validation_state=ValidationState.VALIDATED,
        extractor="test/v1",
    )

    snapshot = make_fact_snapshot(
        source_snapshot_sha256="c" * 64,
        facts=(fact,),
        registry=registry,
    )

    assert snapshot.facts[0].concept_id == "custom.employee_count"
    assert snapshot.registry.get("custom.employee_count") == custom


def test_legacy_adjustments_round_trip_through_immutable_events(tmp_path):
    ledger_path = tmp_path / "ledger.csv"
    ledger_path.write_text(
        HEADER + "TXN-X1-0001,2025-01-01,ACC-1001,Acme,Purchase of equipment,,USD\n",
        encoding="utf-8",
    )
    ledger = load_ledger_source(ledger_path)
    document_hash = "d" * 64
    document = _document(
        document_hash,
        "TXN-X1-0001 actual amount $125.00. Off-ledger obligation $25.00. "
        "Acme is related. Beta is unrestricted.",
    )
    legacy = DocumentFacts(
        reclassifications=[
            Reclassification(
                amount=Decimal("125"),
                counterparty=None,
                txn_id="TXN-X1-0001",
                from_metric=Metric.PROFESSIONAL_SERVICES,
                to_metric=Metric.CAPITAL_EXPENDITURES,
                source_document=document_hash,
            )
        ],
        off_ledger=[
            OffLedgerAmount(
                amount=Decimal("25"),
                metric=Metric.PAYROLL,
                source_document=document_hash,
            )
        ],
        resolved_amounts=[
            ResolvedAmount(
                txn_id="TXN-X1-0001",
                amount=Decimal("125"),
                is_outflow=True,
                source_document=document_hash,
            )
        ],
        related_parties=["Acme"],
        unrestricted_subsidiaries=["Beta"],
    )
    bundle = adapt_legacy_facts(
        legacy=legacy,
        document_sources={document_hash: document},
        observations=ledger.observations,
        account_id="ACC-1001",
        scenario_id="X1",
        period_start=date(2025, 1, 1),
        period_end=date(2025, 12, 31),
        source_snapshot_sha256=canonical_hash("source"),
    )

    restored = legacy_facts_from_bundle(bundle)

    assert restored.reclassifications == legacy.reclassifications
    assert restored.off_ledger == legacy.off_ledger
    assert restored.resolved_amounts == legacy.resolved_amounts
    assert all(event.source_refs for event in bundle.adjustments)
    assert all(event.model_config.get("frozen") for event in bundle.adjustments)


def test_current_engine_consumes_typed_bundle_without_changing_totals(tmp_path):
    ledger_path = tmp_path / "ledger.csv"
    ledger_path.write_text(
        HEADER
        + "TXN-X1-0001,2025-02-01,ACC-1001,Acme,Purchase of equipment,-100.00,USD\n",
        encoding="utf-8",
    )
    ledger = load_ledger_source(ledger_path)
    document_hash = "e" * 64
    document = _document(document_hash, "Off-ledger obligation is $25.00.")
    legacy = DocumentFacts(
        off_ledger=[
            OffLedgerAmount(
                amount=Decimal("25"),
                metric=Metric.CAPITAL_EXPENDITURES,
                source_document=document_hash,
            )
        ]
    )
    bundle = adapt_legacy_facts(
        legacy=legacy,
        document_sources={document_hash: document},
        observations=ledger.observations,
        account_id="ACC-1001",
        scenario_id="X1",
        period_start=date(2025, 1, 1),
        period_end=date(2025, 12, 31),
        source_snapshot_sha256="f" * 64,
    )
    transactions = [item.transaction for item in ledger.observations]

    legacy_total = build_totals(transactions, legacy, "2025-01-01", "2025-12-31").total(
        Metric.CAPITAL_EXPENDITURES
    )
    typed_total = build_totals(transactions, bundle, "2025-01-01", "2025-12-31").total(
        Metric.CAPITAL_EXPENDITURES
    )

    assert legacy_total == typed_total == Decimal("125.00")

    rejected_snapshot = make_fact_snapshot(
        source_snapshot_sha256="f" * 64,
        facts=(),
    )
    rejected_bundle = make_typed_fact_bundle(rejected_snapshot, ())
    rejected_total = build_totals(
        transactions,
        rejected_bundle,
        "2025-01-01",
        "2025-12-31",
    ).total(Metric.CAPITAL_EXPENDITURES)
    assert rejected_total == Decimal("0")


def test_party_matching_tolerates_bounded_mixed_script_ocr_error():
    transaction = RawTransaction(
        txn_id="TXN-X1-0001",
        date="2025-06-01",
        account_id="ACC-1001",
        counterparty="Taraz Holding Group LLP",
        description="General services",
        amount=Decimal("-100.00"),
        currency="USD",
    )
    facts = DocumentFacts(related_parties=['“Тагаз Holding Group" LLP'])

    totals = build_totals(
        [transaction], facts, "2025-01-01", "2025-12-31"
    )

    assert party_names_match(
        transaction.counterparty, facts.related_parties[0]
    )
    assert totals.total(Metric.RELATED_PARTY_PAYMENTS) == Decimal("100.00")
    assert not party_names_match("Acme LLP", "Acne LLP")
