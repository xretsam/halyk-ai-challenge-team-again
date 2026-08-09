"""Build the page-aware document catalog consumed by authority resolution."""

from __future__ import annotations

from collections.abc import Callable, Sequence
from pathlib import Path

from covenant_agent.common.exceptions import DocumentExtractionError
from covenant_agent.ingestion.discover import hash_documents
from covenant_agent.ingestion.ocr_cache import ocr_page
from covenant_agent.ingestion.pdf import native_text_pages
from covenant_agent.resolve.authority import CatalogedDocument, catalog_document
from covenant_agent.sources.builders import (
    document_with_native_pages,
    make_source_page,
    make_source_span,
)
from covenant_agent.sources.models import (
    DocumentSource,
    ExtractionMethod,
    SourceSnapshot,
)


def build_document_catalog(
    document_paths: Sequence[Path],
    source_snapshot: SourceSnapshot | None = None,
    *,
    on_document_error: Callable[[str, str], None] | None = None,
) -> list[CatalogedDocument]:
    """Classify each document from native text plus page-local OCR fallback."""

    discovered = hash_documents(document_paths)
    manifest = {
        document.document_id: document
        for document in (
            source_snapshot.documents if source_snapshot is not None else ()
        )
    }

    catalog: list[CatalogedDocument] = []
    for found in discovered:
        try:
            native_pages = native_text_pages(found.path)
        except (DocumentExtractionError, OSError, UnicodeError) as exc:
            if on_document_error is not None:
                on_document_error(found.content_hash, str(exc))
            continue
        if not native_pages:
            # A valid PDF always exposes at least one physical page. Probe
            # the OCR boundary as well so malformed/empty inputs are reported
            # through the same recoverable document warning path.
            try:
                ocr_page(found.path, 0, found.content_hash)
            except (DocumentExtractionError, OSError, UnicodeError) as exc:
                if on_document_error is not None:
                    on_document_error(found.content_hash, str(exc))
                continue
            if on_document_error is not None:
                on_document_error(found.content_hash, "document contains no pages")
            continue
        source_document = manifest.get(found.content_hash)
        if source_document is None:
            source_document = DocumentSource(
                document_id=found.content_hash,
                content_sha256=found.content_hash,
                relative_paths=(found.path.name,),
                byte_size=found.path.stat().st_size,
            )
        native_source = document_with_native_pages(source_document, native_pages)
        source_pages = list(native_source.pages)
        page_texts: list[str] = []
        for page_index, native_page in enumerate(native_pages):
            native_text = "\n".join(
                block.text
                for block in native_page.blocks
                if not block.text.strip().isdigit()
            )
            if len("".join(native_text.split())) >= 80:
                page_texts.append(native_text)
                continue
            try:
                text = ocr_page(found.path, page_index, found.content_hash)
            except (DocumentExtractionError, OSError, UnicodeError) as exc:
                if on_document_error is not None:
                    on_document_error(
                        found.content_hash,
                        f"page {page_index + 1}: {exc}",
                    )
                page_texts.append(native_text)
                continue
            page_texts.append(text)
            source_pages[page_index] = make_source_page(
                document_id=source_document.document_id,
                page_number=page_index + 1,
                spans=(
                    make_source_span(
                        document_id=source_document.document_id,
                        page_number=page_index + 1,
                        block_index=0,
                        text=text,
                        extraction_method=ExtractionMethod.OCR_TEXT,
                    ),
                ),
            )
        source_document = DocumentSource(
            document_id=native_source.document_id,
            content_sha256=native_source.content_sha256,
            relative_paths=native_source.relative_paths,
            byte_size=native_source.byte_size,
            page_count=len(source_pages),
            pages=tuple(source_pages),
        )
        text = "\n".join(page_texts)
        catalog.append(
            catalog_document(
                found.path,
                found.content_hash,
                text,
                source_document=source_document,
            )
        )
    return catalog
