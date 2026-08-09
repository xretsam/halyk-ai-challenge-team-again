"""Locate text ranges and anchors within canonical document page spans."""

from __future__ import annotations

from collections.abc import Iterable

from covenant_agent.documents.ocr_text import canon
from covenant_agent.sources.builders import document_span_reference
from covenant_agent.sources.models import (
    DocumentSource,
    DocumentSpanReference,
    SourceSpan,
)


def page_text(document: DocumentSource, page_number: int) -> str:
    page = next(
        (item for item in document.pages if item.page_number == page_number), None
    )
    if page is None:
        raise ValueError(f"document has no extracted page {page_number}")
    return "".join(
        span.text for span in sorted(page.spans, key=lambda item: item.block_index)
    )


def document_text(document: DocumentSource, page_separator: str = "\n") -> str:
    return page_separator.join(
        page_text(document, page.page_number)
        for page in sorted(document.pages, key=lambda item: item.page_number)
    )


def references_for_range(
    document: DocumentSource,
    start: int,
    end: int,
    *,
    page_separator: str = "\n",
) -> tuple[DocumentSpanReference, ...]:
    """Return every extracted span overlapping a document-global text range."""

    if start < 0 or end < start:
        raise ValueError("invalid document text range")

    references: list[DocumentSpanReference] = []
    offset = 0
    pages = sorted(document.pages, key=lambda item: item.page_number)
    for page_index, page in enumerate(pages):
        spans = sorted(page.spans, key=lambda item: item.block_index)
        for span in spans:
            span_start = offset + span.char_start
            span_end = offset + span.char_end
            if start < span_end and span_start < end:
                references.append(document_span_reference(span))
        offset += len(page_text(document, page.page_number))
        if page_index + 1 < len(pages):
            offset += len(page_separator)
    return _unique_references(references)


def references_for_terms(
    documents: Iterable[DocumentSource],
    terms: Iterable[str],
) -> tuple[DocumentSpanReference, ...]:
    """Find the best page spans containing a fact's stable textual anchors.

    This is a compatibility locator for the legacy extractors, whose values
    predate page offsets.  It never chooses between equally scoring pages:
    all best matches are retained for later claim-level authority handling.
    """

    needles = tuple(canon(term).strip() for term in terms if term and term.strip())
    candidates: list[tuple[int, SourceSpan]] = []
    for document in documents:
        for page in document.pages:
            for span in page.spans:
                haystack = canon(span.text)
                score = sum(1 for needle in needles if needle in haystack)
                if score:
                    candidates.append((score, span))

    if not candidates:
        return ()
    best_score = max(score for score, _ in candidates)
    return _unique_references(
        document_span_reference(span)
        for score, span in candidates
        if score == best_score
    )


def all_span_references(document: DocumentSource) -> tuple[DocumentSpanReference, ...]:
    return _unique_references(
        document_span_reference(span) for page in document.pages for span in page.spans
    )


def _unique_references(
    references: Iterable[DocumentSpanReference],
) -> tuple[DocumentSpanReference, ...]:
    by_span = {reference.span_id: reference for reference in references}
    return tuple(by_span[key] for key in sorted(by_span))
