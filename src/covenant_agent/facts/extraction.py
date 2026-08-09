"""Build and resolve typed fact candidates for one borrower scenario."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date

from covenant_agent.documents.doctype import DocType
from covenant_agent.documents.facts import (
    DocumentFacts,
    extract_disclosure_facts,
    extract_ownership_facts,
)
from covenant_agent.facts.adapters import (
    adapt_legacy_facts,
    combine_typed_fact_bundles,
)
from covenant_agent.facts.models import TypedFactBundle
from covenant_agent.resolve.authority import AuthorityBundle, CatalogedDocument
from covenant_agent.resolve.claims import (
    AuthorityClaim,
    ClaimResolution,
    DocumentRelation,
    apply_claim_resolution,
    claims_from_bundle,
    relations_from_catalog,
    resolve_claims,
)
from covenant_agent.sources.models import LedgerObservation

_FACT_DOCUMENT_TYPES = {
    DocType.FINANCIAL_STATEMENT_NOTES,
    DocType.TREASURY_MEMO,
    DocType.AGREED_UPON_PROCEDURES,
    DocType.KYC_DOSSIER,
}


@dataclass(frozen=True)
class ResolvedFacts:
    proposed: TypedFactBundle
    accepted: TypedFactBundle
    claims: tuple[AuthorityClaim, ...]
    relations: tuple[DocumentRelation, ...]
    resolution: ClaimResolution


def build_resolved_facts(
    authority: AuthorityBundle,
    observations: Sequence[LedgerObservation],
    *,
    scenario_id: str,
    period_start: date,
    period_end: date,
    source_snapshot_sha256: str,
) -> ResolvedFacts:
    """Extract all candidates, resolve each claim, and return accepted facts."""

    typed_bundles = [
        adapt_legacy_facts(
            legacy=DocumentFacts(),
            document_sources={},
            observations=observations,
            account_id=authority.account_id,
            scenario_id=scenario_id,
            period_start=period_start,
            period_end=period_end,
            source_snapshot_sha256=source_snapshot_sha256,
        )
    ]
    catalog_by_hash: dict[str, CatalogedDocument] = {}
    for document in authority.candidates:
        if (
            document.doc_type not in _FACT_DOCUMENT_TYPES
            or document.source_document is None
        ):
            continue
        catalog_by_hash[document.content_hash] = document
        extracted = (
            extract_ownership_facts(document.text, document.content_hash)
            if document.doc_type is DocType.KYC_DOSSIER
            else extract_disclosure_facts(document.text, document.content_hash)
        )
        typed_bundles.append(
            adapt_legacy_facts(
                legacy=extracted,
                document_sources={
                    document.content_hash: document.source_document,
                },
                observations=(),
                account_id=authority.account_id,
                scenario_id=scenario_id,
                period_start=period_start,
                period_end=period_end,
                source_snapshot_sha256=source_snapshot_sha256,
            )
        )

    proposed = combine_typed_fact_bundles(typed_bundles)
    relations = relations_from_catalog(authority.candidates)
    claims = claims_from_bundle(
        proposed,
        account_id=authority.account_id,
        period_start=period_start,
        period_end=period_end,
        document_catalog=catalog_by_hash,
        relations=relations,
    )
    resolution = resolve_claims(
        claims,
        account_id=authority.account_id,
        period_start=period_start,
        period_end=period_end,
    )
    return ResolvedFacts(
        proposed=proposed,
        accepted=apply_claim_resolution(proposed, resolution),
        claims=claims,
        relations=relations,
        resolution=resolution,
    )
