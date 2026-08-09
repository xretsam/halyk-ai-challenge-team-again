"""Deterministic builders for canonical input-source records."""

from __future__ import annotations

import csv
import json
from collections import defaultdict
from collections.abc import Iterable, Mapping, Sequence
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from covenant_agent.common.exceptions import CovenantAgentError
from covenant_agent.ingestion.dataset import LEDGER_COLUMNS, Dataset
from covenant_agent.ingestion.discover import hash_file
from covenant_agent.ingestion.pdf import NativeTextPage
from covenant_agent.ledger.model import RawTransaction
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
from covenant_agent.sources.hashing import canonical_hash, sha256_text


def _relative_path(path: Path, root: Path | None) -> str:
    if root is not None:
        try:
            return path.relative_to(root).as_posix()
        except ValueError:
            pass
    return path.name


def _parse_amount(raw: str | None) -> Decimal | None:
    text = (raw or "").strip()
    if not text:
        return None
    try:
        amount = Decimal(text)
    except InvalidOperation as exc:
        raise ValueError(f"malformed amount {raw!r}") from exc
    if not amount.is_finite():
        raise ValueError(f"non-finite amount {raw!r}")
    return amount


def _raw_row_payload(row: Mapping[str | None, Any]) -> list[list[Any]]:
    """Preserve every CSV field while making column order irrelevant."""

    pairs = [
        [key if key is not None else "$extra", value]
        for key, value in row.items()
    ]
    return sorted(pairs, key=lambda pair: pair[0])


def _transaction_semantics(transaction: RawTransaction) -> dict[str, Any]:
    return {
        "txn_id": transaction.txn_id,
        "date": transaction.date,
        "account_id": transaction.account_id,
        "counterparty": transaction.counterparty,
        "description": transaction.description,
        "amount": transaction.amount,
        "currency": transaction.currency,
    }


def load_ledger_source(csv_path: Path, *, root: Path | None = None) -> LedgerSource:
    """Load all valid ledger rows and retain structured issues for bad rows.

    The tuple order and physical row numbers reflect the original CSV for
    operator traceability.  Observation and ledger semantic hashes do not
    include physical order, so row reordering leaves calculation semantics
    unchanged.
    """

    if not csv_path.is_file():
        raise CovenantAgentError(f"ledger CSV not found: {csv_path}")

    content_sha256 = hash_file(csv_path)
    observations: list[LedgerObservation] = []
    issues: list[LedgerIngestionIssue] = []

    try:
        with csv_path.open(newline="", encoding="utf-8-sig") as handle:
            reader = csv.DictReader(handle)
            fieldnames = reader.fieldnames or []
            missing_columns = sorted(LEDGER_COLUMNS - set(fieldnames))
            if missing_columns:
                issues.append(
                    LedgerIngestionIssue(
                        ledger_sha256=content_sha256,
                        source_row_number=1,
                        source_row_sha256=canonical_hash(
                            {"schema": "ledger_header/v1", "fields": fieldnames}
                        ),
                        code="missing_columns",
                        message=f"missing required columns: {', '.join(missing_columns)}",
                    )
                )
            for row_number, row in enumerate(reader, start=2):
                source_row_sha256 = canonical_hash(
                    {"schema": "ledger_source_row/v1", "fields": _raw_row_payload(row)}
                )
                try:
                    raw_amount = row["amount"] or ""
                    transaction = RawTransaction(
                        txn_id=(row["txn_id"] or "").strip(),
                        date=(row["date"] or "").strip(),
                        account_id=(row["account_id"] or "").strip(),
                        counterparty=row["counterparty"] or "",
                        description=row["description"] or "",
                        amount=_parse_amount(raw_amount),
                        currency=(row["currency"] or "").strip(),
                    )
                    observation_id = canonical_hash(
                        {
                            "schema": "ledger_observation/v1",
                            "transaction": _transaction_semantics(transaction),
                        }
                    )
                    observations.append(
                        LedgerObservation(
                            observation_id=observation_id,
                            ledger_sha256=content_sha256,
                            source_row_number=row_number,
                            source_row_sha256=source_row_sha256,
                            raw_amount=raw_amount,
                            transaction=transaction,
                        )
                    )
                except (KeyError, TypeError, ValueError) as exc:
                    code = "missing_column" if isinstance(exc, KeyError) else "invalid_row"
                    issues.append(
                        LedgerIngestionIssue(
                            ledger_sha256=content_sha256,
                            source_row_number=row_number,
                            source_row_sha256=source_row_sha256,
                            code=code,
                            message=str(exc),
                        )
                    )
    except (OSError, UnicodeError, csv.Error) as exc:
        raise CovenantAgentError(f"could not read ledger CSV {csv_path}: {exc}") from exc

    semantic_sha256 = canonical_hash(
        {
            "schema": "ledger_source/v1",
            "observations": sorted(
                observation.observation_id for observation in observations
            ),
            "invalid_rows": sorted(
                (issue.code, issue.source_row_sha256) for issue in issues
            ),
        }
    )
    return LedgerSource(
        content_sha256=content_sha256,
        semantic_sha256=semantic_sha256,
        relative_path=_relative_path(csv_path, root),
        byte_size=csv_path.stat().st_size,
        observations=tuple(observations),
        issues=tuple(issues),
    )


def make_source_span(
    *,
    document_id: str,
    page_number: int,
    block_index: int,
    text: str,
    extraction_method: ExtractionMethod,
    bounding_box: BoundingBox | Sequence[Decimal | int | str | float] | None = None,
    char_start: int = 0,
) -> SourceSpan:
    """Create a stable span from native PDF text or OCR output."""

    box: BoundingBox | None
    if bounding_box is None or isinstance(bounding_box, BoundingBox):
        box = bounding_box
    else:
        if len(bounding_box) != 4:
            raise ValueError("bounding_box must contain exactly four coordinates")
        box = BoundingBox(
            x0=Decimal(str(bounding_box[0])),
            y0=Decimal(str(bounding_box[1])),
            x1=Decimal(str(bounding_box[2])),
            y1=Decimal(str(bounding_box[3])),
        )

    text_sha256 = sha256_text(text)
    span_id = canonical_hash(
        {
            "schema": "document_span/v1",
            "document_id": document_id,
            "page_number": page_number,
            "block_index": block_index,
            "char_start": char_start,
            "text_sha256": text_sha256,
            "extraction_method": extraction_method.value,
            "bounding_box": box.model_dump(mode="python") if box is not None else None,
        }
    )
    return SourceSpan(
        span_id=span_id,
        document_id=document_id,
        page_number=page_number,
        block_index=block_index,
        char_start=char_start,
        char_end=char_start + len(text),
        text=text,
        text_sha256=text_sha256,
        extraction_method=extraction_method,
        bounding_box=box,
    )


def make_source_page(
    *, document_id: str, page_number: int, spans: Iterable[SourceSpan]
) -> SourcePage:
    ordered = tuple(sorted(spans, key=lambda span: span.block_index))
    if any(span.document_id != document_id for span in ordered):
        raise ValueError("all page spans must belong to document_id")
    page_text = "".join(span.text for span in ordered)
    return SourcePage(
        page_number=page_number,
        page_text_sha256=sha256_text(page_text),
        spans=ordered,
    )


def document_with_text_pages(
    document: DocumentSource,
    page_texts: Sequence[str],
    extraction_method: ExtractionMethod,
) -> DocumentSource:
    """Attach one full-page span per extracted native-text or OCR page."""

    pages = tuple(
        make_source_page(
            document_id=document.document_id,
            page_number=index,
            spans=(
                make_source_span(
                    document_id=document.document_id,
                    page_number=index,
                    block_index=0,
                    text=text,
                    extraction_method=extraction_method,
                ),
            ),
        )
        for index, text in enumerate(page_texts, start=1)
    )
    return _replace_document_pages(document, pages)


def document_with_native_pages(
    document: DocumentSource, pages: Sequence[NativeTextPage]
) -> DocumentSource:
    """Attach native PDF blocks while retaining their source coordinates."""

    source_pages: list[SourcePage] = []
    for page in pages:
        char_start = 0
        spans: list[SourceSpan] = []
        for block in page.blocks:
            spans.append(
                make_source_span(
                    document_id=document.document_id,
                    page_number=page.page_number,
                    block_index=block.block_index,
                    text=block.text,
                    extraction_method=ExtractionMethod.NATIVE_TEXT,
                    bounding_box=block.bounding_box,
                    char_start=char_start,
                )
            )
            char_start += len(block.text)
        source_pages.append(
            make_source_page(
                document_id=document.document_id,
                page_number=page.page_number,
                spans=spans,
            )
        )
    return _replace_document_pages(document, tuple(source_pages))


def _replace_document_pages(
    document: DocumentSource, pages: tuple[SourcePage, ...]
) -> DocumentSource:
    return DocumentSource(
        document_id=document.document_id,
        content_sha256=document.content_sha256,
        relative_paths=document.relative_paths,
        byte_size=document.byte_size,
        page_count=len(pages),
        pages=pages,
    )


def extract_native_document(document: DocumentSource, pdf_path: Path) -> DocumentSource:
    """Extract a manifest document's native text into canonical page spans."""

    if hash_file(pdf_path) != document.content_sha256:
        raise ValueError("PDF bytes do not match the manifest document")
    from covenant_agent.ingestion.pdf import native_text_pages

    return document_with_native_pages(document, native_text_pages(pdf_path))


def extract_ocr_document(document: DocumentSource, pdf_path: Path) -> DocumentSource:
    """OCR a manifest document into canonical full-page source spans."""

    if hash_file(pdf_path) != document.content_sha256:
        raise ValueError("PDF bytes do not match the manifest document")
    from covenant_agent.ingestion.ocr_cache import ocr_document_pages

    return document_with_text_pages(
        document,
        ocr_document_pages(pdf_path, document.content_sha256),
        ExtractionMethod.OCR_TEXT,
    )


def document_span_reference(span: SourceSpan) -> DocumentSpanReference:
    return DocumentSpanReference(
        document_id=span.document_id,
        content_sha256=span.document_id,
        page_number=span.page_number,
        span_id=span.span_id,
    )


def ledger_row_reference(observation: LedgerObservation) -> LedgerRowReference:
    return LedgerRowReference(
        ledger_sha256=observation.ledger_sha256,
        source_row_number=observation.source_row_number,
        source_row_sha256=observation.source_row_sha256,
        observation_id=observation.observation_id,
        txn_id=observation.transaction.txn_id,
    )


def _document_manifest(dataset: Dataset) -> tuple[DocumentSource, ...]:
    by_hash: dict[str, list[Path]] = defaultdict(list)
    for path in dataset.documents:
        by_hash[hash_file(path)].append(path)

    return tuple(
        DocumentSource(
            document_id=content_sha256,
            content_sha256=content_sha256,
            relative_paths=tuple(
                sorted(_relative_path(path, dataset.root) for path in paths)
            ),
            byte_size=paths[0].stat().st_size,
        )
        for content_sha256, paths in sorted(by_hash.items())
    )


def _template_source(dataset: Dataset) -> TemplateSource:
    content_sha256 = hash_file(dataset.template)
    try:
        parsed = json.loads(
            dataset.template.read_text(encoding="utf-8-sig"),
            parse_float=Decimal,
        )
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise CovenantAgentError(f"could not read template {dataset.template}: {exc}") from exc
    return TemplateSource(
        content_sha256=content_sha256,
        semantic_sha256=canonical_hash(
            {"schema": "submission_template/v1", "template": parsed}
        ),
        relative_path=_relative_path(dataset.template, dataset.root),
        byte_size=dataset.template.stat().st_size,
    )


def build_source_snapshot(dataset: Dataset) -> SourceSnapshot:
    """Build the content and semantic identities for a discovered dataset."""

    documents = _document_manifest(dataset)
    ledger = load_ledger_source(dataset.ledger, root=dataset.root)
    template = _template_source(dataset)

    document_content_multiset = sorted(hash_file(path) for path in dataset.documents)
    content_sha256 = canonical_hash(
        {
            "schema": "source_snapshot_content/v1",
            "documents": document_content_multiset,
            "ledger": ledger.content_sha256,
            "template": template.content_sha256,
        }
    )
    semantic_sha256 = canonical_hash(
        {
            "schema": "source_snapshot_semantics/v1",
            "documents": sorted(document.document_id for document in documents),
            "ledger": ledger.semantic_sha256,
            "template": template.semantic_sha256,
        }
    )
    return SourceSnapshot(
        content_sha256=content_sha256,
        semantic_sha256=semantic_sha256,
        documents=documents,
        ledger=ledger,
        template=template,
    )
