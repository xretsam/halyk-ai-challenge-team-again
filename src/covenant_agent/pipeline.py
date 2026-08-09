"""Single production orchestrator for covenant-compliance runs.

The pipeline coordinates canonical inputs, document cataloging, claim-resolved
facts, covenant compilation, immutable binding, deterministic calculation,
evidence, and independent verification. Stage implementations live in their
domain modules; this module remains the only production execution path.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date
from pathlib import Path

from covenant_agent.binding.binder import bind_specification
from covenant_agent.calc.cells import CellResult, cell_from_execution, unresolved_cell
from covenant_agent.common.exceptions import CovenantAgentError
from covenant_agent.covenants.compilation import compile_covenants
from covenant_agent.covenants.llm_fallback import FallbackCompiler
from covenant_agent.diagnostics import Diagnostics
from covenant_agent.evidence.runtime import find_runtime_evidence
from covenant_agent.facts.extraction import build_resolved_facts
from covenant_agent.ingestion.catalog import build_document_catalog
from covenant_agent.ingestion.discover import (
    discover_documents,
    hash_documents,
    hash_file,
)
from covenant_agent.ledger.loader import (
    build_account_scenario_map,
    ledger_reporting_year,
)
from covenant_agent.resolve.authority import resolve_authorities
from covenant_agent.reporting.models import IssueSeverity, IssueStage
from covenant_agent.runtime.evaluator import execute_plan
from covenant_agent.sources.builders import load_ledger_source
from covenant_agent.sources.hashing import canonical_hash
from covenant_agent.sources.models import (
    LedgerObservation,
    LedgerSource,
    SourceSnapshot,
)
from covenant_agent.verify.runtime import verify_execution

__all__ = ["CellResult", "run"]


def _document_paths(documents: Path | Sequence[Path]) -> list[Path]:
    if isinstance(documents, Path):
        return [found.path for found in discover_documents(documents)]
    return list(documents)


def _load_ledger(
    ledger_csv: Path,
    document_paths: Sequence[Path],
    source_snapshot: SourceSnapshot | None,
) -> tuple[LedgerSource, str]:
    if source_snapshot is not None:
        if hash_file(ledger_csv) != source_snapshot.ledger.content_sha256:
            raise CovenantAgentError(
                "source snapshot does not match the supplied ledger"
            )
        return source_snapshot.ledger, source_snapshot.semantic_sha256

    ledger = load_ledger_source(ledger_csv)
    partial_snapshot_sha256 = canonical_hash(
        {
            "schema": "partial_source_snapshot/v1",
            "documents": sorted(
                found.content_hash for found in hash_documents(document_paths)
            ),
            "ledger": ledger.semantic_sha256,
        }
    )
    return ledger, partial_snapshot_sha256


def _observations_by_scenario(
    observations: Sequence[LedgerObservation],
) -> dict[str, list[LedgerObservation]]:
    grouped: dict[str, list[LedgerObservation]] = {}
    for observation in observations:
        grouped.setdefault(observation.transaction.scenario_id, []).append(observation)
    return grouped


def run(
    documents: Path | Sequence[Path],
    ledger_csv: Path,
    template_answers: dict,
    diagnostics: Diagnostics | None = None,
    fallback: FallbackCompiler | None = None,
    *,
    source_snapshot: SourceSnapshot | None = None,
) -> dict[tuple[str, str], CellResult]:
    """Visit and evaluate every template cell through the canonical path."""

    document_paths = _document_paths(documents)
    ledger, source_snapshot_sha256 = _load_ledger(
        ledger_csv,
        document_paths,
        source_snapshot,
    )
    transactions = [item.transaction for item in ledger.observations]
    if not transactions:
        raise CovenantAgentError(f"no valid transactions parsed from {ledger_csv}")

    report = diagnostics or Diagnostics()
    report.note_ledger_issues(ledger)

    account_to_scenario = build_account_scenario_map(transactions)
    scenario_to_account = {
        scenario: account for account, scenario in account_to_scenario.items()
    }
    observation_groups = _observations_by_scenario(ledger.observations)
    year = ledger_reporting_year(transactions)
    period_start = date(year, 1, 1)
    period_end = date(year, 12, 31)

    catalog = build_document_catalog(
        document_paths,
        source_snapshot,
        on_document_error=report.note_document_failure,
    )
    report.note_catalog(catalog)
    results: dict[tuple[str, str], CellResult] = {}

    for scenario_id, clauses in template_answers.items():
        account_id = scenario_to_account.get(scenario_id)
        if account_id is None:
            report.scenarios_without_account.append(scenario_id)
            for clause in clauses:
                report.record_issue(
                    severity=IssueSeverity.WARNING,
                    stage=IssueStage.ORCHESTRATION,
                    code="SCENARIO_NOT_IN_LEDGER",
                    message="Template scenario has no unique ledger account.",
                    scenario_id=scenario_id,
                    clause_id=clause,
                    recommended_action="Review scenario identifiers and ledger account mapping.",
                )
                results[(scenario_id, clause)] = unresolved_cell(
                    scenario_id,
                    clause,
                    "scenario_not_in_ledger",
                )
            continue

        try:
            authority = resolve_authorities(account_id, catalog)
            report.note_authorities(scenario_id, authority)
            compilation = compile_covenants(
                authority,
                len(clauses),
                year,
                fallback,
            )
            resolved_facts = build_resolved_facts(
                authority,
                observation_groups.get(scenario_id, ()),
                scenario_id=scenario_id,
                period_start=period_start,
                period_end=period_end,
                source_snapshot_sha256=source_snapshot_sha256,
            )
        except CovenantAgentError as exc:
            # Domain failures are recoverable at scenario scope. Validation
            # and programming errors deliberately remain outside this catch
            # and reach the fatal CLI boundary instead of being disguised as
            # an ordinary missing-data case.
            report.record_issue(
                severity=IssueSeverity.WARNING,
                stage=IssueStage.ORCHESTRATION,
                code="SCENARIO_PROCESSING_FAILED",
                message=str(exc),
                scenario_id=scenario_id,
                account_id=account_id,
                recommended_action="Review this scenario's sources and retry it independently.",
            )
            for clause in clauses:
                results[(scenario_id, clause)] = unresolved_cell(
                    scenario_id,
                    clause,
                    "scenario_processing_failed",
                )
            continue
        report.note_claim_resolution(scenario_id, resolved_facts.resolution)
        outcomes = {item.clause: item for item in compilation.clauses}

        for clause in clauses:
            cell_key = (scenario_id, clause)
            if clause in compilation.model_assisted:
                report.model_assisted_clauses.append(f"{scenario_id}.{clause}")
            outcome = outcomes.get(clause)
            specification = compilation.specifications.get(clause)
            if specification is None:
                report.uncompiled_clauses.append(f"{scenario_id}.{clause}")
                report.record_issue(
                    severity=IssueSeverity.WARNING,
                    stage=IssueStage.SPECIFICATION,
                    code="COVENANT_SPECIFICATION_UNAVAILABLE",
                    message=outcome.reason if outcome is not None else "Clause was not compiled.",
                    scenario_id=scenario_id,
                    account_id=account_id,
                    clause_id=clause,
                    source_refs=outcome.source_refs if outcome is not None else (),
                    fallback_used=(
                        "model_proposal_rejected"
                        if outcome is not None and outcome.model_assisted
                        else "none"
                    ),
                    recommended_action="Review the clause definition or provide a validated semantic proposal.",
                )
                results[cell_key] = unresolved_cell(
                    scenario_id,
                    clause,
                    outcome.reason if outcome is not None else "clause_not_compiled",
                )
                continue

            plan = bind_specification(
                specification,
                resolved_facts,
                observation_groups.get(scenario_id, ()),
            )
            calculation = execute_plan(plan)
            evidence = find_runtime_evidence(plan, calculation)
            verification = verify_execution(plan, calculation, resolved_facts)
            cell = cell_from_execution(
                scenario_id,
                clause,
                plan,
                calculation,
                evidence,
                verification,
            )
            if clause in compilation.model_assisted:
                cell.notes.append("clause_compiled_by_model")
            if not cell.resolved:
                report.unresolved_cells.append(
                    f"{scenario_id}.{clause}: {', '.join(cell.notes) or 'unknown'}"
                )
                stage = (
                    IssueStage.VERIFICATION
                    if cell.verification_passed is False
                    else IssueStage.BINDING
                    if any(state != "bound" for state in cell.binding_states.values())
                    else IssueStage.CALCULATION
                )
                source_refs = tuple(
                    reference
                    for binding in plan.binding_snapshot.bindings
                    if binding.state.value != "bound"
                    for candidate in binding.candidates
                    for reference in candidate.source_refs
                )
                report.record_issue(
                    severity=(
                        IssueSeverity.ERROR
                        if cell.state.value == "error"
                        else IssueSeverity.WARNING
                    ),
                    stage=stage,
                    code=(cell.issues[0] if cell.issues else cell.state.value.upper()),
                    message=", ".join(cell.notes) or "Cell could not be released.",
                    scenario_id=scenario_id,
                    account_id=account_id,
                    clause_id=clause,
                    source_refs=source_refs,
                    recoverable=True,
                    recommended_action="Review the cell's binding and calculation report.",
                )
            results[cell_key] = cell

    if fallback is not None:
        report.note_fallback(fallback)
    return results
