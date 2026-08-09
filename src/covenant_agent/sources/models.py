"""Immutable source and provenance contracts.

Paths and source row numbers are retained for operator diagnostics, but stable
identities are derived from content.  Consequently a rename or input ordering
change cannot alter the semantic identity of an observation or document span.
"""

from __future__ import annotations

from decimal import Decimal, InvalidOperation
from enum import StrEnum
from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from covenant_agent.ledger.model import RawTransaction
from covenant_agent.sources.hashing import canonical_hash, sha256_text

Sha256 = Annotated[str, Field(pattern=r"^[0-9a-f]{64}$")]
PositiveInt = Annotated[int, Field(ge=1)]
NonNegativeInt = Annotated[int, Field(ge=0)]


class _FrozenModel(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ExtractionMethod(StrEnum):
    """How a document span entered the canonical source layer."""

    NATIVE_TEXT = "native_text"
    OCR_TEXT = "ocr_text"


class BoundingBox(_FrozenModel):
    """PDF-coordinate rectangle for a text block, in source page units."""

    x0: Decimal
    y0: Decimal
    x1: Decimal
    y1: Decimal

    @field_validator("x0", "y0", "x1", "y1")
    @classmethod
    def _coordinates_must_be_finite(cls, value: Decimal) -> Decimal:
        if not value.is_finite():
            raise ValueError("bounding-box coordinates must be finite")
        return value

    @model_validator(mode="after")
    def _bounds_must_be_ordered(self) -> "BoundingBox":
        if self.x1 < self.x0 or self.y1 < self.y0:
            raise ValueError("bounding-box maximum must not precede its minimum")
        return self


class SourceSpan(_FrozenModel):
    """A content-addressed text span on one document page."""

    span_id: Sha256
    document_id: Sha256
    page_number: PositiveInt
    block_index: NonNegativeInt
    char_start: NonNegativeInt
    char_end: NonNegativeInt
    text: str
    text_sha256: Sha256
    extraction_method: ExtractionMethod
    bounding_box: BoundingBox | None = None

    @model_validator(mode="after")
    def _character_range_must_match_text(self) -> "SourceSpan":
        if self.char_end < self.char_start:
            raise ValueError("span char_end must not precede char_start")
        if self.char_end - self.char_start != len(self.text):
            raise ValueError("span character range length must equal text length")
        if sha256_text(self.text) != self.text_sha256:
            raise ValueError("span text hash does not match its text")
        expected_span_id = canonical_hash(
            {
                "schema": "document_span/v1",
                "document_id": self.document_id,
                "page_number": self.page_number,
                "block_index": self.block_index,
                "char_start": self.char_start,
                "text_sha256": self.text_sha256,
                "extraction_method": self.extraction_method.value,
                "bounding_box": (
                    self.bounding_box.model_dump(mode="python")
                    if self.bounding_box is not None
                    else None
                ),
            }
        )
        if self.span_id != expected_span_id:
            raise ValueError("span ID does not match its content and location")
        return self


class SourcePage(_FrozenModel):
    """Extracted spans from one physical page."""

    page_number: PositiveInt
    page_text_sha256: Sha256
    spans: tuple[SourceSpan, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _spans_must_belong_to_page(self) -> "SourcePage":
        if any(span.page_number != self.page_number for span in self.spans):
            raise ValueError("all spans must belong to their containing page")
        indices = [span.block_index for span in self.spans]
        if len(indices) != len(set(indices)):
            raise ValueError("source-page block indexes must be unique")
        page_text = "".join(
            span.text for span in sorted(self.spans, key=lambda item: item.block_index)
        )
        if sha256_text(page_text) != self.page_text_sha256:
            raise ValueError("page text hash does not match its spans")
        return self


class DocumentSource(_FrozenModel):
    """One immutable input document plus any extracted page/span records."""

    document_id: Sha256
    content_sha256: Sha256
    relative_paths: tuple[str, ...]
    byte_size: NonNegativeInt
    page_count: NonNegativeInt | None = None
    pages: tuple[SourcePage, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _document_invariants(self) -> "DocumentSource":
        if self.document_id != self.content_sha256:
            raise ValueError("document_id must equal its content hash")
        if not self.relative_paths or len(self.relative_paths) != len(set(self.relative_paths)):
            raise ValueError("document relative paths must be non-empty and unique")
        page_numbers = [page.page_number for page in self.pages]
        if len(page_numbers) != len(set(page_numbers)):
            raise ValueError("document page numbers must be unique")
        for page in self.pages:
            if any(span.document_id != self.document_id for span in page.spans):
                raise ValueError("all spans must belong to their containing document")
        if self.page_count is not None and any(
            page_number > self.page_count for page_number in page_numbers
        ):
            raise ValueError("extracted page lies beyond document page_count")
        return self


class LedgerObservation(_FrozenModel):
    """A validated ledger row with both physical and semantic provenance."""

    observation_id: Sha256
    ledger_sha256: Sha256
    source_row_number: PositiveInt
    source_row_sha256: Sha256
    raw_amount: str
    transaction: RawTransaction

    @model_validator(mode="after")
    def _observation_identity_must_match(self) -> "LedgerObservation":
        amount = self.transaction.amount
        if amount is None:
            if self.raw_amount.strip():
                raise ValueError("unresolved ledger amount must have a blank source value")
        else:
            if not amount.is_finite():
                raise ValueError("ledger amount must be finite")
            try:
                raw_amount = Decimal(self.raw_amount.strip())
            except (InvalidOperation, ValueError) as exc:
                raise ValueError("raw ledger amount is not Decimal-compatible") from exc
            if raw_amount != amount:
                raise ValueError("raw ledger amount does not match the transaction amount")

        expected_observation_id = canonical_hash(
            {
                "schema": "ledger_observation/v1",
                "transaction": {
                    "txn_id": self.transaction.txn_id,
                    "date": self.transaction.date,
                    "account_id": self.transaction.account_id,
                    "counterparty": self.transaction.counterparty,
                    "description": self.transaction.description,
                    "amount": amount,
                    "currency": self.transaction.currency,
                },
            }
        )
        if self.observation_id != expected_observation_id:
            raise ValueError("observation ID does not match its transaction semantics")
        return self


class LedgerIngestionIssue(_FrozenModel):
    """A ledger row that could not become an observation."""

    ledger_sha256: Sha256
    source_row_number: PositiveInt
    source_row_sha256: Sha256
    code: str
    message: str


class LedgerSource(_FrozenModel):
    """Physical ledger file and the observations recoverable from it."""

    content_sha256: Sha256
    semantic_sha256: Sha256
    relative_path: str
    byte_size: NonNegativeInt
    observations: tuple[LedgerObservation, ...]
    issues: tuple[LedgerIngestionIssue, ...] = Field(default_factory=tuple)

    @model_validator(mode="after")
    def _children_must_belong_to_ledger(self) -> "LedgerSource":
        if any(
            observation.ledger_sha256 != self.content_sha256
            for observation in self.observations
        ):
            raise ValueError("all observations must belong to their containing ledger")
        if any(issue.ledger_sha256 != self.content_sha256 for issue in self.issues):
            raise ValueError("all ingestion issues must belong to their containing ledger")
        expected_semantic_sha256 = canonical_hash(
            {
                "schema": "ledger_source/v1",
                "observations": sorted(
                    observation.observation_id for observation in self.observations
                ),
                "invalid_rows": sorted(
                    (issue.code, issue.source_row_sha256) for issue in self.issues
                ),
            }
        )
        if self.semantic_sha256 != expected_semantic_sha256:
            raise ValueError("ledger semantic hash does not match its observations")
        return self


class TemplateSource(_FrozenModel):
    """Content and schema-semantic identities of the submission template."""

    content_sha256: Sha256
    semantic_sha256: Sha256
    relative_path: str
    byte_size: NonNegativeInt


class SourceSnapshot(_FrozenModel):
    """Canonical inventory of one run's source inputs.

    ``content_sha256`` changes for any byte-level input change.  The separate
    ``semantic_sha256`` is deliberately insensitive to filenames, document
    order, ledger row order, JSON key order, and equivalent Decimal spelling.
    """

    schema_version: Literal["1"] = "1"
    content_sha256: Sha256
    semantic_sha256: Sha256
    documents: tuple[DocumentSource, ...]
    ledger: LedgerSource
    template: TemplateSource

    @model_validator(mode="after")
    def _documents_must_be_unique(self) -> "SourceSnapshot":
        document_ids = [document.document_id for document in self.documents]
        if len(document_ids) != len(set(document_ids)):
            raise ValueError("source snapshot contains duplicate document content")
        expected_semantic_sha256 = canonical_hash(
            {
                "schema": "source_snapshot_semantics/v1",
                "documents": sorted(document_ids),
                "ledger": self.ledger.semantic_sha256,
                "template": self.template.semantic_sha256,
            }
        )
        if self.semantic_sha256 != expected_semantic_sha256:
            raise ValueError("snapshot semantic hash does not match its sources")
        document_content_multiset = sorted(
            document.document_id
            for document in self.documents
            for _ in document.relative_paths
        )
        expected_content_sha256 = canonical_hash(
            {
                "schema": "source_snapshot_content/v1",
                "documents": document_content_multiset,
                "ledger": self.ledger.content_sha256,
                "template": self.template.content_sha256,
            }
        )
        if self.content_sha256 != expected_content_sha256:
            raise ValueError("snapshot content hash does not match its sources")
        return self


class DocumentSpanReference(_FrozenModel):
    """Compact provenance pointer embedded in a later claim or fact."""

    kind: Literal["document_span"] = "document_span"
    document_id: Sha256
    content_sha256: Sha256
    page_number: PositiveInt
    span_id: Sha256

    @model_validator(mode="after")
    def _content_identity_must_match(self) -> "DocumentSpanReference":
        if self.document_id != self.content_sha256:
            raise ValueError("document reference content hash must equal document_id")
        return self


class LedgerRowReference(_FrozenModel):
    """Compact provenance pointer embedded in a later claim or fact."""

    kind: Literal["ledger_row"] = "ledger_row"
    ledger_sha256: Sha256
    source_row_number: PositiveInt
    source_row_sha256: Sha256
    observation_id: Sha256
    txn_id: str


SourceReference = Annotated[
    DocumentSpanReference | LedgerRowReference,
    Field(discriminator="kind"),
]
