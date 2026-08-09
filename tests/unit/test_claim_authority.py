"""P3 source-bound claim-level authority behavior."""

from __future__ import annotations

from datetime import date
from decimal import Decimal
from pathlib import Path

from covenant_agent.documents.doctype import DocType, Lifecycle, extract_reporting_year
from covenant_agent.facts.extraction import build_resolved_facts
from covenant_agent.facts.adapters import (
    combine_typed_fact_bundles,
    make_adjustment_event,
    make_fact_record,
    make_fact_snapshot,
    make_typed_fact_bundle,
)
from covenant_agent.facts.models import (
    AdjustmentKind,
    BooleanValue,
    FactDimensions,
    FactPresence,
    ValidationState,
)
from covenant_agent.resolve.authority import CatalogedDocument
from covenant_agent.resolve.authority import AuthorityBundle
from covenant_agent.resolve.claims import (
    ClaimDisposition,
    RelationKind,
    apply_claim_resolution,
    claims_from_bundle,
    relations_from_catalog,
    resolve_claims,
)
from covenant_agent.sources.builders import document_with_text_pages
from covenant_agent.sources.builders import load_ledger_source
from covenant_agent.sources.location import all_span_references
from covenant_agent.sources.models import DocumentSource, ExtractionMethod

START = date(2025, 1, 1)
END = date(2025, 12, 31)


def _source(document_hash: str, text: str) -> DocumentSource:
    return document_with_text_pages(
        DocumentSource(
            document_id=document_hash,
            content_sha256=document_hash,
            relative_paths=(f"{document_hash[:4]}.pdf",),
            byte_size=len(text),
        ),
        (text,),
        ExtractionMethod.OCR_TEXT,
    )


def _catalog(
    document_hash: str,
    source: DocumentSource,
    *,
    doc_type: DocType,
    lifecycle: Lifecycle,
    reports: tuple[str, ...] = (),
    reporting_year: int | None = 2025,
    accounts: tuple[str, ...] = ("ACC-1001",),
) -> CatalogedDocument:
    return CatalogedDocument(
        path=Path(source.relative_paths[0]),
        content_hash=document_hash,
        doc_type=doc_type,
        lifecycle=lifecycle,
        accounts=accounts,
        audit_report_ids=reports,
        reporting_year=reporting_year,
        text="\n".join(span.text for page in source.pages for span in page.spans),
        source_document=source,
    )


def _party_fact(
    document: DocumentSource,
    party: str,
    value: bool,
    *,
    account_id: str = "ACC-1001",
):
    return make_fact_record(
        concept_id="party.related",
        value=BooleanValue(value=value),
        presence=FactPresence.OBSERVED,
        dimensions=FactDimensions(entity_id=account_id, counterparty=party),
        source_refs=all_span_references(document),
        validation_state=ValidationState.VALIDATED,
        extractor="test/v1",
    )


def _bundle(*facts, events=()):
    snapshot = make_fact_snapshot(
        source_snapshot_sha256="f" * 64,
        facts=facts,
    )
    return make_typed_fact_bundle(snapshot, events)


def test_equal_authority_conflict_isolated_from_unrelated_claim():
    first = _source("a" * 64, "Acme is related.")
    second = _source("b" * 64, "Acme is not related. Beta is related.")
    documents = {
        "a"
        * 64: _catalog(
            "a" * 64, first, doc_type=DocType.KYC_DOSSIER, lifecycle=Lifecycle.CURRENT
        ),
        "b"
        * 64: _catalog(
            "b" * 64, second, doc_type=DocType.KYC_DOSSIER, lifecycle=Lifecycle.CURRENT
        ),
    }
    proposed = _bundle(
        _party_fact(first, "Acme", True),
        _party_fact(second, "Acme", False),
        _party_fact(second, "Beta", True),
    )
    claims = claims_from_bundle(
        proposed,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog=documents,
    )

    resolution = resolve_claims(
        claims,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )
    resolved = apply_claim_resolution(proposed, resolution)

    decisions = {decision.assertion_key: decision for decision in resolution.decisions}
    assert decisions["party.related:acme"].disposition is ClaimDisposition.CONFLICTED
    assert decisions["party.related:beta"].disposition is ClaimDisposition.ACCEPTED
    assert [fact.dimensions.counterparty for fact in resolved.fact_snapshot.facts] == [
        "Beta"
    ]


def test_stale_and_foreign_scope_claims_cannot_override_current_claim():
    current = _source("c" * 64, "Acme is related now.")
    stale = _source("d" * 64, "Acme was not related.")
    current_catalog = _catalog(
        "c" * 64, current, doc_type=DocType.KYC_DOSSIER, lifecycle=Lifecycle.CURRENT
    )
    stale_catalog = _catalog(
        "d" * 64, stale, doc_type=DocType.KYC_DOSSIER, lifecycle=Lifecycle.SUPERSEDED
    )
    current_bundle = _bundle(_party_fact(current, "Acme", True))
    stale_bundle = _bundle(_party_fact(stale, "Acme", False))
    current_claims = claims_from_bundle(
        current_bundle,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog={"c" * 64: current_catalog},
    )
    stale_claims = claims_from_bundle(
        stale_bundle,
        account_id="ACC-1001",
        period_start=date(2024, 1, 1),
        period_end=date(2024, 12, 31),
        document_catalog={"d" * 64: stale_catalog},
    )

    resolution = resolve_claims(
        (*current_claims, *stale_claims),
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )

    decision = resolution.decisions[0]
    assert decision.disposition is ClaimDisposition.ACCEPTED
    assert decision.accepted_claim_id == current_claims[0].claim_id

    stale_only = resolve_claims(
        stale_claims,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )
    assert stale_only.decisions[0].disposition is ClaimDisposition.REJECTED
    assert "stale_lifecycle" in stale_only.decisions[0].reason

    foreign_bundle = _bundle(
        _party_fact(current, "Acme", True, account_id="ACC-9999")
    )
    foreign_claims = claims_from_bundle(
        foreign_bundle,
        account_id="ACC-9999",
        period_start=START,
        period_end=END,
        document_catalog={"c" * 64: current_catalog},
    )
    foreign_only = resolve_claims(
        foreign_claims,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )
    assert foreign_only.decisions[0].disposition is ClaimDisposition.REJECTED
    assert "foreign_scope" in foreign_only.decisions[0].reason


def test_document_account_scope_is_validated_independently_of_run_context():
    source = _source("6" * 64, "Acme is related to ACC-9999.")
    document = _catalog(
        "6" * 64,
        source,
        doc_type=DocType.KYC_DOSSIER,
        lifecycle=Lifecycle.CURRENT,
        accounts=("ACC-9999",),
    )
    proposed = _bundle(_party_fact(source, "Acme", True))
    claims = claims_from_bundle(
        proposed,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog={document.content_hash: document},
        relations=relations_from_catalog((document,)),
    )

    resolution = resolve_claims(
        claims,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )

    assert resolution.decisions[0].disposition is ClaimDisposition.REJECTED
    assert resolution.decisions[0].reason == "foreign_scope"


def test_claim_spanning_multiple_documents_is_rejected_as_ambiguous():
    first = _source("7" * 64, "Acme appears in one dossier.")
    second = _source("8" * 64, "Acme appears in another dossier.")
    fact = make_fact_record(
        concept_id="party.related",
        value=BooleanValue(value=True),
        presence=FactPresence.OBSERVED,
        dimensions=FactDimensions(entity_id="ACC-1001", counterparty="Acme"),
        source_refs=(*all_span_references(first), *all_span_references(second)),
        validation_state=ValidationState.VALIDATED,
        extractor="test/v1",
    )
    documents = {
        "7"
        * 64: _catalog(
            "7" * 64,
            first,
            doc_type=DocType.KYC_DOSSIER,
            lifecycle=Lifecycle.CURRENT,
        ),
        "8"
        * 64: _catalog(
            "8" * 64,
            second,
            doc_type=DocType.KYC_DOSSIER,
            lifecycle=Lifecycle.CURRENT,
        ),
    }
    claims = claims_from_bundle(
        _bundle(fact),
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog=documents,
    )

    resolution = resolve_claims(
        claims,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )

    assert resolution.decisions[0].disposition is ClaimDisposition.REJECTED
    assert resolution.decisions[0].reason == "ambiguous_source"


def test_referenced_final_aup_overrides_notes_at_claim_level():
    notes_source = _source("e" * 64, "AR-77-1 TXN-X1-0001 remains payroll.")
    aup_source = _source("1" * 64, "AR-77-1 TXN-X1-0001 reclassified to capex.")
    notes = _catalog(
        "e" * 64,
        notes_source,
        doc_type=DocType.FINANCIAL_STATEMENT_NOTES,
        lifecycle=Lifecycle.CURRENT,
        reports=("AR-77-1",),
    )
    aup = _catalog(
        "1" * 64,
        aup_source,
        doc_type=DocType.AGREED_UPON_PROCEDURES,
        lifecycle=Lifecycle.FINAL,
        reports=("AR-77-1",),
    )
    notes_event = make_adjustment_event(
        kind=AdjustmentKind.RECLASSIFICATION,
        account_id="ACC-1001",
        source_refs=all_span_references(notes_source),
        target_txn_id="TXN-X1-0001",
        amount=Decimal("100"),
        currency="USD",
        to_concept_id="payroll",
    )
    aup_event = make_adjustment_event(
        kind=AdjustmentKind.RECLASSIFICATION,
        account_id="ACC-1001",
        source_refs=all_span_references(aup_source),
        target_txn_id="TXN-X1-0001",
        amount=Decimal("100"),
        currency="USD",
        to_concept_id="capital_expenditures",
    )
    proposed = combine_typed_fact_bundles(
        (_bundle(events=(notes_event,)), _bundle(events=(aup_event,)))
    )
    catalog = {notes.content_hash: notes, aup.content_hash: aup}

    without_relation = claims_from_bundle(
        proposed,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog=catalog,
    )
    without_resolution = resolve_claims(
        without_relation,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )
    assert without_resolution.decisions[0].accepted_assertion_id == notes_event.event_id

    relations = relations_from_catalog(catalog.values())
    assert any(relation.kind is RelationKind.REFERENCES for relation in relations)
    with_relation = claims_from_bundle(
        proposed,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog=catalog,
        relations=relations,
    )
    with_resolution = resolve_claims(
        with_relation,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )
    assert with_resolution.decisions[0].accepted_assertion_id == aup_event.event_id


def test_production_fact_path_uses_claim_resolution_over_candidate_documents(tmp_path):
    ledger_path = tmp_path / "ledger.csv"
    ledger_path.write_text(
        "txn_id,date,account_id,counterparty,description,amount,currency\n"
        "TXN-X1-0001,2025-02-01,ACC-1001,Acme,Purchase of equipment,,USD\n",
        encoding="utf-8",
    )
    ledger = load_ledger_source(ledger_path)
    text = (
        "Операция TXN-X1-0001: сумма не отражена в выгрузке реестра; "
        "фактическая сумма операции составляет $125.00 (расход)."
    )
    source = _source("2" * 64, text)
    treasury = _catalog(
        "2" * 64,
        source,
        doc_type=DocType.TREASURY_MEMO,
        lifecycle=Lifecycle.CURRENT,
    )
    authority = AuthorityBundle(
        account_id="ACC-1001",
        candidates=(treasury,),
    )

    resolved = build_resolved_facts(
        authority,
        ledger.observations,
        scenario_id="X1",
        period_start=START,
        period_end=END,
        source_snapshot_sha256="3" * 64,
    )

    assert all(
        decision.disposition is ClaimDisposition.ACCEPTED
        for decision in resolved.resolution.decisions
    )
    resolved_events = [
        event
        for event in resolved.accepted.adjustments
        if event.kind is AdjustmentKind.RESOLVED_LEDGER_AMOUNT
    ]
    assert len(resolved_events) == 1
    assert resolved_events[0].amount == Decimal("125.00")


def test_unsupported_assertion_is_preserved_as_rejected_decision():
    source = _source("4" * 64, "An unknown reclassification is proposed.")
    document = _catalog(
        "4" * 64,
        source,
        doc_type=DocType.FINANCIAL_STATEMENT_NOTES,
        lifecycle=Lifecycle.CURRENT,
    )
    event = make_adjustment_event(
        kind=AdjustmentKind.RECLASSIFICATION,
        account_id="ACC-1001",
        source_refs=all_span_references(source),
        validation_state=ValidationState.UNSUPPORTED,
        target_txn_id="TXN-X1-0001",
        amount=Decimal("100"),
        currency="USD",
        to_concept_id=None,
    )
    proposed = _bundle(events=(event,))
    claims = claims_from_bundle(
        proposed,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog={document.content_hash: document},
    )

    resolution = resolve_claims(
        claims,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )
    resolved = apply_claim_resolution(proposed, resolution)

    assert resolution.decisions[0].disposition is ClaimDisposition.REJECTED
    assert resolution.decisions[0].reason == "assertion_unsupported"
    assert resolved.adjustments == ()


def test_explicit_document_period_rejects_stale_claim_without_guessing():
    text = "Отчетный год: 2024. TXN-X1-0001 переведена в капитальные затраты."
    source = _source("5" * 64, text)
    document = _catalog(
        "5" * 64,
        source,
        doc_type=DocType.FINANCIAL_STATEMENT_NOTES,
        lifecycle=Lifecycle.CURRENT,
        reporting_year=extract_reporting_year(text),
    )
    event = make_adjustment_event(
        kind=AdjustmentKind.RECLASSIFICATION,
        account_id="ACC-1001",
        source_refs=all_span_references(source),
        target_txn_id="TXN-X1-0001",
        amount=Decimal("100"),
        currency="USD",
        to_concept_id="capital_expenditures",
    )
    proposed = _bundle(events=(event,))
    relations = relations_from_catalog((document,))
    claims = claims_from_bundle(
        proposed,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
        document_catalog={document.content_hash: document},
        relations=relations,
    )

    resolution = resolve_claims(
        claims,
        account_id="ACC-1001",
        period_start=START,
        period_end=END,
    )

    assert extract_reporting_year(text) == 2024
    assert extract_reporting_year("Отчетный год 2024; отчетный год 2025") is None
    assert resolution.decisions[0].disposition is ClaimDisposition.REJECTED
    assert resolution.decisions[0].reason == "stale_period"
