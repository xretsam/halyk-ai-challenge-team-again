"""P4 clause segmentation and semantic-specification compilation."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import date

from covenant_agent.covenants.llm_fallback import FallbackCompiler
from covenant_agent.covenants.parser import parse_clause, split_clauses
from covenant_agent.covenants.section_locator import extract_covenant_section_text
from covenant_agent.covenants.specification import (
    CovenantSpecification,
    CoverageDisposition,
    SpecificationOrigin,
    specification_from_covenant,
)
from covenant_agent.facts.models import ConceptRegistry
from covenant_agent.facts.registry import default_registry
from covenant_agent.resolve.authority import AuthorityBundle
from covenant_agent.sources.location import all_span_references, references_for_terms
from covenant_agent.sources.models import SourceReference


@dataclass(frozen=True)
class ClauseCompilation:
    clause: str
    disposition: CoverageDisposition
    reason: str
    source_refs: tuple[SourceReference, ...]
    specification: CovenantSpecification | None = None
    model_assisted: bool = False


@dataclass(frozen=True)
class CompilationResult:
    clauses: tuple[ClauseCompilation, ...]

    @property
    def specifications(self) -> dict[str, CovenantSpecification]:
        return {
            item.clause: item.specification
            for item in self.clauses
            if item.specification is not None
        }

    @property
    def model_assisted(self) -> frozenset[str]:
        return frozenset(item.clause for item in self.clauses if item.model_assisted)


def compile_covenants(
    authority: AuthorityBundle,
    clauses_expected: int,
    year: int,
    fallback: FallbackCompiler | None = None,
    *,
    registry: ConceptRegistry | None = None,
) -> CompilationResult:
    """Compile every material clause or retain an explicit disposition."""

    selected_registry = registry or default_registry()
    agreement = authority.agreement
    if agreement is None or agreement.source_document is None:
        reason = "missing_covenant_agreement"
        if agreement is not None:
            reason = "agreement_missing_source_provenance"
        return CompilationResult(
            clauses=tuple(
                ClauseCompilation(
                    clause=f"6.{index}",
                    disposition=CoverageDisposition.UNSUPPORTED,
                    reason=reason,
                    source_refs=(),
                )
                for index in range(1, clauses_expected + 1)
            )
        )

    section = extract_covenant_section_text(agreement.text)
    segmented = split_clauses(section, expected=clauses_expected)
    outcomes: list[ClauseCompilation] = []
    for number, text in segmented.items():
        references = references_for_terms(
            (agreement.source_document,),
            (number,),
        ) or all_span_references(agreement.source_document)
        covenant = parse_clause(number, text, f"{year}-01-01", f"{year}-12-31")
        if covenant is None and fallback is not None:
            specification = fallback.compile_specification(
                number,
                text,
                date(year, 1, 1),
                date(year, 12, 31),
                agreement.source_document,
                selected_registry,
            )
            if specification is not None:
                outcomes.append(
                    ClauseCompilation(
                        clause=number,
                        disposition=CoverageDisposition.COVERED,
                        reason="compiled_semantic_specification",
                        source_refs=references,
                        specification=specification,
                        model_assisted=True,
                    )
                )
                continue
        if covenant is None:
            outcomes.append(
                ClauseCompilation(
                    clause=number,
                    disposition=CoverageDisposition.UNSUPPORTED,
                    reason="clause_structure_not_compiled",
                    source_refs=references,
                )
            )
            continue
        try:
            specification = specification_from_covenant(
                covenant,
                agreement.source_document,
                selected_registry,
                origin=SpecificationOrigin.DETERMINISTIC,
            )
        except ValueError as exc:
            outcomes.append(
                ClauseCompilation(
                    clause=number,
                    disposition=CoverageDisposition.UNSUPPORTED,
                    reason=f"invalid_semantic_specification:{exc}",
                    source_refs=references,
                )
            )
            continue
        outcomes.append(
            ClauseCompilation(
                clause=number,
                disposition=CoverageDisposition.COVERED,
                reason="compiled_semantic_specification",
                source_refs=references,
                specification=specification,
            )
        )

    present = {item.clause for item in outcomes}
    for index in range(1, clauses_expected + 1):
        number = f"6.{index}"
        if number not in present:
            outcomes.append(
                ClauseCompilation(
                    clause=number,
                    disposition=CoverageDisposition.UNSUPPORTED,
                    reason="clause_span_not_found",
                    source_refs=all_span_references(agreement.source_document),
                )
            )
    return CompilationResult(clauses=tuple(sorted(outcomes, key=lambda item: item.clause)))
