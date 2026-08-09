"""P1 canonical source and provenance contracts."""

from __future__ import annotations

from decimal import Decimal

import pytest
from pydantic import ValidationError

from covenant_agent.ingestion.pdf import NativeTextBlock, NativeTextPage
from covenant_agent.sources.builders import (
    document_span_reference,
    document_with_native_pages,
    ledger_row_reference,
    load_ledger_source,
    make_source_page,
    make_source_span,
)
from covenant_agent.sources.models import DocumentSource, ExtractionMethod

HEADER = "txn_id,date,account_id,counterparty,description,amount,currency\n"


def test_ledger_observation_retains_signed_decimal_and_source_row(tmp_path):
    ledger_path = tmp_path / "ledger.csv"
    ledger_path.write_text(
        HEADER + "TXN-X1-0001,2025-01-01,ACC-1001,Acme,Purchase,-100.00,USD\n",
        encoding="utf-8",
    )

    source = load_ledger_source(ledger_path, root=tmp_path)

    assert source.relative_path == "ledger.csv"
    assert source.issues == ()
    observation = source.observations[0]
    assert observation.source_row_number == 2
    assert observation.raw_amount == "-100.00"
    assert observation.transaction.amount == Decimal("-100.00")
    assert len(observation.source_row_sha256) == 64
    reference = ledger_row_reference(observation)
    assert reference.txn_id == "TXN-X1-0001"
    assert reference.observation_id == observation.observation_id


def test_bad_ledger_row_becomes_structured_issue_and_other_rows_continue(tmp_path):
    ledger_path = tmp_path / "ledger.csv"
    ledger_path.write_text(
        HEADER
        + "TXN-X1-0001,2025-01-01,ACC-1001,Acme,Purchase,-100.00,USD\n"
        + "NOT-A-TXN,2025-01-02,ACC-1001,Acme,Broken,not-money,USD\n"
        + "TXN-X1-0002,2025-01-03,ACC-1001,Acme,Refund,25.00,USD\n",
        encoding="utf-8",
    )

    source = load_ledger_source(ledger_path)

    assert [item.transaction.txn_id for item in source.observations] == [
        "TXN-X1-0001",
        "TXN-X1-0002",
    ]
    assert len(source.issues) == 1
    assert source.issues[0].source_row_number == 3
    assert source.issues[0].code == "invalid_row"
    assert source.issues[0].message


def test_missing_ledger_header_columns_are_reported_even_without_data_rows(tmp_path):
    ledger_path = tmp_path / "broken.csv"
    ledger_path.write_text("txn_id,amount\n", encoding="utf-8")

    source = load_ledger_source(ledger_path)

    assert source.observations == ()
    assert len(source.issues) == 1
    assert source.issues[0].source_row_number == 1
    assert source.issues[0].code == "missing_columns"


def test_ledger_semantics_ignore_row_order_and_decimal_spelling(tmp_path):
    first = tmp_path / "first.csv"
    second = tmp_path / "second.csv"
    first.write_text(
        HEADER
        + "TXN-X1-0001,2025-01-01,ACC-1001,Acme,A,-100.00,USD\n"
        + "TXN-X1-0002,2025-01-02,ACC-1001,Acme,B,25.0,USD\n",
        encoding="utf-8",
    )
    second.write_text(
        HEADER
        + "TXN-X1-0002,2025-01-02,ACC-1001,Acme,B,25.000,USD\n"
        + "TXN-X1-0001,2025-01-01,ACC-1001,Acme,A,-100,USD\n",
        encoding="utf-8",
    )

    source_a = load_ledger_source(first)
    source_b = load_ledger_source(second)

    assert source_a.content_sha256 != source_b.content_sha256
    assert source_a.semantic_sha256 == source_b.semantic_sha256
    assert sorted(item.observation_id for item in source_a.observations) == sorted(
        item.observation_id for item in source_b.observations
    )


def test_native_spans_retain_bounding_boxes_and_stable_references():
    document_hash = "a" * 64
    document = DocumentSource(
        document_id=document_hash,
        content_sha256=document_hash,
        relative_paths=("documents/opaque.pdf",),
        byte_size=123,
    )
    native_page = NativeTextPage(
        page_number=1,
        blocks=(
            NativeTextBlock(
                block_index=0,
                text="Clause 6.1",
                bounding_box=(10.25, 20.5, 100.75, 44.0),
            ),
            NativeTextBlock(
                block_index=1,
                text=" limit USD 100000",
                bounding_box=(10.25, 45.0, 180.0, 66.0),
            ),
        ),
    )

    extracted = document_with_native_pages(document, (native_page,))
    first_span = extracted.pages[0].spans[0]

    assert extracted.page_count == 1
    assert first_span.extraction_method is ExtractionMethod.NATIVE_TEXT
    assert first_span.bounding_box is not None
    assert first_span.bounding_box.x0 == Decimal("10.25")
    assert extracted.pages[0].spans[1].char_start == len("Clause 6.1")
    assert document_span_reference(first_span).content_sha256 == document_hash


def test_span_hash_changes_with_extraction_method_but_text_hash_does_not():
    document_hash = "b" * 64
    native = make_source_span(
        document_id=document_hash,
        page_number=1,
        block_index=0,
        text="same source text",
        extraction_method=ExtractionMethod.NATIVE_TEXT,
    )
    ocr = make_source_span(
        document_id=document_hash,
        page_number=1,
        block_index=0,
        text="same source text",
        extraction_method=ExtractionMethod.OCR_TEXT,
    )

    assert native.text_sha256 == ocr.text_sha256
    assert native.span_id != ocr.span_id
    page = make_source_page(document_id=document_hash, page_number=1, spans=(native,))
    with pytest.raises(ValidationError):
        page.page_number = 2
