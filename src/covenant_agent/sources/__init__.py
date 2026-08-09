"""Canonical, immutable input-source models and snapshot builders.

This package is deliberately below covenant interpretation and calculation:
it records what the input files contained, where it appeared, and how it was
extracted.  Later phases may derive claims and facts from these records without
losing the ability to trace them back to immutable source content.
"""

from covenant_agent.sources.builders import (
    build_source_snapshot,
    document_span_reference,
    document_with_native_pages,
    document_with_text_pages,
    extract_native_document,
    extract_ocr_document,
    ledger_row_reference,
    load_ledger_source,
    make_source_page,
    make_source_span,
)
from covenant_agent.sources.hashing import canonical_hash

from covenant_agent.sources.models import (
    BoundingBox,
    DocumentSource,
    DocumentSpanReference,
    ExtractionMethod,
    LedgerIngestionIssue,
    LedgerObservation,
    LedgerRowReference,
    LedgerSource,
    SourcePage,
    SourceSnapshot,
    SourceSpan,
    TemplateSource,
)

__all__ = [
    "BoundingBox",
    "build_source_snapshot",
    "canonical_hash",
    "DocumentSource",
    "DocumentSpanReference",
    "document_span_reference",
    "document_with_native_pages",
    "document_with_text_pages",
    "ExtractionMethod",
    "extract_native_document",
    "extract_ocr_document",
    "LedgerIngestionIssue",
    "LedgerObservation",
    "LedgerRowReference",
    "ledger_row_reference",
    "LedgerSource",
    "load_ledger_source",
    "make_source_page",
    "make_source_span",
    "SourcePage",
    "SourceSnapshot",
    "SourceSpan",
    "TemplateSource",
]
