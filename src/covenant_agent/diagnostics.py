"""Run diagnostics.

On an unfamiliar corpus the useful question is not "what is the answer" but
"where did the pipeline lose its footing" -- which borrowers have no
authority for a purpose, which clauses failed to compile, which cells could
not be computed. Under a submission deadline that has to be visible in
seconds, so the pipeline reports it rather than leaving it to be dug out of
audit records.
"""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path

from covenant_agent.documents.doctype import DocType, Lifecycle
from covenant_agent.reporting.models import IssueDraft, IssueSeverity, IssueStage
from covenant_agent.resolve.authority import AuthorityBundle, CatalogedDocument
from covenant_agent.sources.models import SourceReference


@dataclass
class Diagnostics:
    document_types: Counter[str] = field(default_factory=Counter)
    lifecycles: Counter[str] = field(default_factory=Counter)
    authority_warnings: list[str] = field(default_factory=list)
    claim_decisions: list[dict] = field(default_factory=list)
    uncompiled_clauses: list[str] = field(default_factory=list)
    unresolved_cells: list[str] = field(default_factory=list)
    scenarios_without_account: list[str] = field(default_factory=list)
    model_assisted_clauses: list[str] = field(default_factory=list)
    model_rejections: list[str] = field(default_factory=list)
    models_used: list[str] = field(default_factory=list)
    model_requests: int = 0
    model_calls: int = 0
    model_cache_hits: int = 0
    issues: list[IssueDraft] = field(default_factory=list)

    def record_issue(
        self,
        *,
        severity: IssueSeverity,
        stage: IssueStage,
        code: str,
        message: str,
        scenario_id: str | None = None,
        account_id: str | None = None,
        clause_id: str | None = None,
        source_refs: tuple[SourceReference, ...] = (),
        recoverable: bool = True,
        fallback_used: str = "none",
        recommended_action: str = "Review the source data and stage diagnostics.",
    ) -> None:
        self.issues.append(
            IssueDraft(
                severity=severity,
                stage=stage,
                code=code,
                message=message,
                scenario_id=scenario_id,
                account_id=account_id,
                clause_id=clause_id,
                source_refs=source_refs,
                recoverable=recoverable,
                fallback_used=fallback_used,
                recommended_action=recommended_action,
            )
        )

    def note_ledger_issues(self, ledger: object) -> None:
        for issue in getattr(ledger, "issues", ()):
            self.record_issue(
                severity=IssueSeverity.WARNING,
                stage=IssueStage.INGESTION,
                code=f"LEDGER_{str(issue.code).upper()}",
                message=issue.message,
                recommended_action=f"Review ledger source row {issue.source_row_number}.",
            )

    def note_document_failure(self, document_id: str, message: str) -> None:
        self.record_issue(
            severity=IssueSeverity.WARNING,
            stage=IssueStage.INGESTION,
            code="DOCUMENT_EXTRACTION_FAILED",
            message=f"Document {document_id} could not be extracted: {message}",
            recommended_action="Repair the PDF or install the required PDF/OCR capability.",
        )

    def note_catalog(self, catalog: list[CatalogedDocument]) -> None:
        for document in catalog:
            self.document_types[document.doc_type.value] += 1
            self.lifecycles[document.lifecycle.value] += 1

    def note_authorities(self, scenario_id: str, bundle: AuthorityBundle) -> None:
        self.authority_warnings.extend(
            f"{scenario_id}/{bundle.account_id}: {warning}"
            for warning in bundle.warnings
        )
        for warning in bundle.warnings:
            self.record_issue(
                severity=IssueSeverity.WARNING,
                stage=IssueStage.AUTHORITY,
                code=warning.split(":", 1)[0].upper(),
                message=warning,
                scenario_id=scenario_id,
                account_id=bundle.account_id,
                recommended_action="Review document identity, lifecycle, and account scope.",
            )

    def note_claim_resolution(self, scenario_id: str, resolution: object) -> None:
        """Retain claim decisions without coupling diagnostics to P3 models."""

        account_id = str(getattr(resolution, "account_id", ""))
        for decision in getattr(resolution, "decisions", ()):
            disposition = str(
                getattr(decision.disposition, "value", decision.disposition)
            )
            record = {
                "scenario_id": scenario_id,
                "account_id": account_id,
                "assertion_key": decision.assertion_key,
                "disposition": disposition,
                "accepted_claim_id": decision.accepted_claim_id,
                "accepted_assertion_id": decision.accepted_assertion_id,
                "considered_claim_ids": list(decision.considered_claim_ids),
                "reason": decision.reason,
                "source_refs": [
                    reference.model_dump(mode="json")
                    for reference in decision.source_refs
                ],
            }
            self.claim_decisions.append(record)
            if disposition != "accepted":
                self.authority_warnings.append(
                    f"{scenario_id}/{account_id}: claim_{disposition}:"
                    f"{decision.assertion_key}:{decision.reason}"
                )
                self.record_issue(
                    severity=IssueSeverity.WARNING,
                    stage=IssueStage.AUTHORITY,
                    code=f"CLAIM_{disposition.upper()}",
                    message=decision.reason,
                    scenario_id=scenario_id,
                    account_id=account_id,
                    source_refs=tuple(decision.source_refs),
                    recommended_action="Review the conflicting or unsupported source claim.",
                )

    def note_fallback(self, fallback: object) -> None:
        """Record what the model fallback contributed, if anything.

        ``models_used`` is what the submission's ``model`` field must name:
        a model that actually produced part of an answer has to be
        declared, and one that never ran must not be.
        """
        self.models_used = sorted(getattr(fallback, "models_used", ()) or ())
        self.model_requests = int(getattr(fallback, "requests_made", 0) or 0)
        self.model_calls = int(getattr(fallback, "calls_made", 0) or 0)
        self.model_cache_hits = max(0, self.model_requests - self.model_calls)
        self.model_rejections.extend(getattr(fallback, "rejections", ()) or ())
        for rejection in getattr(fallback, "rejections", ()) or ():
            self.record_issue(
                severity=IssueSeverity.WARNING,
                stage=IssueStage.MODEL,
                code="MODEL_PROPOSAL_REJECTED",
                message=str(rejection),
                fallback_used="model_proposal_rejected",
                recommended_action="Review the clause or retry with another configured provider.",
            )

    @property
    def is_clean(self) -> bool:
        return not (
            self.authority_warnings
            or self.uncompiled_clauses
            or self.unresolved_cells
            or self.scenarios_without_account
            or self.issues
        )

    def render(self) -> str:
        lines: list[str] = []
        relevant = {kind.value for kind in DocType if kind is not DocType.OTHER}
        classified = {k: v for k, v in self.document_types.items() if k in relevant}
        lines.append(
            "classified documents: "
            + (", ".join(f"{k}={v}" for k, v in sorted(classified.items())) or "none")
            + f"  (other={self.document_types.get(DocType.OTHER.value, 0)})"
        )
        interesting = {
            k: v for k, v in self.lifecycles.items() if k != Lifecycle.UNKNOWN.value
        }
        lines.append(
            "lifecycles: "
            + (", ".join(f"{k}={v}" for k, v in sorted(interesting.items())) or "none")
        )

        if self.models_used:
            lines.append("models consulted: " + ", ".join(self.models_used))

        for label, items in (
            ("scenarios with no ledger account", self.scenarios_without_account),
            ("authority warnings", self.authority_warnings),
            ("clauses that did not compile", self.uncompiled_clauses),
            ("clauses compiled by a model", self.model_assisted_clauses),
            ("model proposals rejected", self.model_rejections),
            ("cells left unresolved", self.unresolved_cells),
        ):
            if items:
                lines.append(f"{label} ({len(items)}):")
                lines.extend(f"    {item}" for item in items[:20])
                if len(items) > 20:
                    lines.append(f"    ... and {len(items) - 20} more")

        if self.is_clean:
            lines.append("no gaps: every scenario resolved, every clause compiled")
        return "\n".join(lines)

    def write(self, path: Path) -> None:
        import json

        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {
                    "document_types": dict(self.document_types),
                    "lifecycles": dict(self.lifecycles),
                    "scenarios_without_account": self.scenarios_without_account,
                    "authority_warnings": self.authority_warnings,
                    "claim_decisions": self.claim_decisions,
                    "uncompiled_clauses": self.uncompiled_clauses,
                    "model_assisted_clauses": self.model_assisted_clauses,
                    "model_rejections": self.model_rejections,
                    "models_used": self.models_used,
                    "model_telemetry": {
                        "requests": self.model_requests,
                        "provider_calls": self.model_calls,
                        "cache_hits": self.model_cache_hits,
                    },
                    "unresolved_cells": self.unresolved_cells,
                    "issues": [
                        {
                            **issue.__dict__,
                            "severity": issue.severity.value,
                            "stage": issue.stage.value,
                            "source_refs": [
                                reference.model_dump(mode="json")
                                for reference in issue.source_refs
                            ],
                        }
                        for issue in self.issues
                    ],
                    "clean": self.is_clean,
                },
                indent=2,
                ensure_ascii=False,
            ),
            encoding="utf-8",
        )
