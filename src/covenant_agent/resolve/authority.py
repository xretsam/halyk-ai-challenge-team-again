"""Document catalog and agreement-level authority compatibility boundary.

Only the effective covenant agreement is selected as a whole document.
Financial, KYC, treasury, and AUP assertions are deliberately left in the
candidate set and resolved independently by ``resolve/claims.py``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

from covenant_agent.documents.doctype import (
    DocType,
    Lifecycle,
    build_signals,
    classify_lifecycle,
    classify_type,
    extract_accounts,
    extract_audit_report_ids,
    extract_reporting_year,
)
from covenant_agent.sources.models import DocumentSource


@dataclass(frozen=True)
class CatalogedDocument:
    path: Path
    content_hash: str
    doc_type: DocType
    lifecycle: Lifecycle
    accounts: tuple[str, ...]
    audit_report_ids: tuple[str, ...]
    reporting_year: int | None
    text: str
    source_document: DocumentSource | None = None


@dataclass
class AuthorityBundle:
    account_id: str
    agreement: CatalogedDocument | None = None
    candidates: tuple[CatalogedDocument, ...] = ()
    warnings: list[str] = field(default_factory=list)


def catalog_document(
    path: Path,
    content_hash: str,
    text: str,
    source_document: DocumentSource | None = None,
) -> CatalogedDocument:
    signals = build_signals(text)
    doc_type = classify_type(signals)
    return CatalogedDocument(
        path=path,
        content_hash=content_hash,
        doc_type=doc_type,
        lifecycle=classify_lifecycle(doc_type, signals),
        accounts=extract_accounts(text),
        audit_report_ids=extract_audit_report_ids(text),
        reporting_year=extract_reporting_year(text),
        text=text,
        source_document=source_document,
    )


def _single(
    candidates: list[CatalogedDocument],
    authority_name: str,
    warnings: list[str],
) -> CatalogedDocument | None:
    if len(candidates) == 1:
        return candidates[0]
    if not candidates:
        warnings.append(f"missing_authority:{authority_name}")
        return None
    warnings.append(f"ambiguous_authority:{authority_name}:{len(candidates)}")
    return None


def resolve_authorities(
    account_id: str,
    documents: list[CatalogedDocument],
) -> AuthorityBundle:
    """Select only the current agreement; preserve all account candidates."""

    candidates = tuple(doc for doc in documents if account_id in doc.accounts)
    warnings: list[str] = []
    agreements = [
        document
        for document in candidates
        if document.doc_type is DocType.LOAN_AGREEMENT
        and document.lifecycle is Lifecycle.CURRENT
    ]
    agreement = _single(agreements, "covenant_terms", warnings)
    return AuthorityBundle(
        account_id=account_id,
        agreement=agreement,
        candidates=candidates,
        warnings=warnings,
    )
