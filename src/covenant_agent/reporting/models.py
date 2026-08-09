"""Typed, non-secret issue records used by all recoverable stage boundaries."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum

from covenant_agent.sources.models import SourceReference


class IssueSeverity(StrEnum):
    WARNING = "WARNING"
    ERROR = "ERROR"
    FATAL = "FATAL"


class IssueStage(StrEnum):
    INGESTION = "ingestion"
    AUTHORITY = "authority"
    SPECIFICATION = "specification"
    BINDING = "binding"
    CALCULATION = "calculation"
    EVIDENCE = "evidence"
    VERIFICATION = "verification"
    MODEL = "model"
    PUBLICATION = "publication"
    ORCHESTRATION = "orchestration"


@dataclass(frozen=True)
class IssueDraft:
    severity: IssueSeverity
    stage: IssueStage
    code: str
    message: str
    scenario_id: str | None = None
    account_id: str | None = None
    clause_id: str | None = None
    source_refs: tuple[SourceReference, ...] = ()
    recoverable: bool = True
    fallback_used: str = "none"
    recommended_action: str = "Review the source data and stage diagnostics."
