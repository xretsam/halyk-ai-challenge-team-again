"""Agreement selection remains separate from claim-level fact authority."""

from pathlib import Path

from covenant_agent.documents.doctype import DocType, Lifecycle
from covenant_agent.resolve.authority import CatalogedDocument, resolve_authorities


def _document(
    document_hash: str,
    doc_type: DocType,
    lifecycle: Lifecycle,
) -> CatalogedDocument:
    return CatalogedDocument(
        path=Path(f"{document_hash[:4]}.pdf"),
        content_hash=document_hash,
        doc_type=doc_type,
        lifecycle=lifecycle,
        accounts=("ACC-1001",),
        audit_report_ids=(),
        reporting_year=2025,
        text="",
    )


def test_fact_document_ambiguity_does_not_create_whole_document_warning():
    agreement = _document("a" * 64, DocType.LOAN_AGREEMENT, Lifecycle.CURRENT)
    first_kyc = _document("b" * 64, DocType.KYC_DOSSIER, Lifecycle.CURRENT)
    second_kyc = _document("c" * 64, DocType.KYC_DOSSIER, Lifecycle.CURRENT)

    authority = resolve_authorities(
        "ACC-1001",
        [agreement, first_kyc, second_kyc],
    )

    assert authority.agreement == agreement
    assert authority.candidates == (agreement, first_kyc, second_kyc)
    assert authority.warnings == []


def test_agreement_ambiguity_remains_explicit():
    first = _document("d" * 64, DocType.LOAN_AGREEMENT, Lifecycle.CURRENT)
    second = _document("e" * 64, DocType.LOAN_AGREEMENT, Lifecycle.CURRENT)

    authority = resolve_authorities("ACC-1001", [first, second])

    assert authority.agreement is None
    assert authority.warnings == ["ambiguous_authority:covenant_terms:2"]
