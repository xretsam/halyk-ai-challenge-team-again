"""Build content-addressed calculation, warning, and run reports."""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping
from typing import TYPE_CHECKING

from covenant_agent.calc.cells import CellResult
from covenant_agent.reporting.models import IssueDraft
from covenant_agent.sources.hashing import canonical_hash

if TYPE_CHECKING:
    from covenant_agent.diagnostics import Diagnostics

_SECRET = re.compile(
    r"(?i)(?:sk|gsk)[_-][a-z0-9_-]{8,}|"
    r"(?:api[_-]?key|token)\s*[=:]\s*\S+|"
    r"(?:ANTHROPIC|GROQ|OPENAI)_API_KEY\s*=\s*\S+"
)
_ABSOLUTE_PATH = re.compile(r"(?<![A-Za-z0-9])/(?:home|Users|root|tmp)/\S+")


def run_id(source_snapshot_sha256: str) -> str:
    return canonical_hash(
        {
            "schema": "covenant_agent_run/v1",
            "source_snapshot_sha256": source_snapshot_sha256,
        }
    )


def _redact(message: str) -> str:
    return _ABSOLUTE_PATH.sub("[path]", _SECRET.sub("[secret]", message))


def _issue_key(issue: IssueDraft) -> tuple[object, ...]:
    return (
        issue.severity,
        issue.stage,
        issue.code,
        issue.scenario_id,
        issue.account_id,
        issue.clause_id,
        _redact(issue.message),
        issue.recoverable,
        issue.fallback_used,
        issue.recommended_action,
    )


def build_warnings_report(
    diagnostics: "Diagnostics",
    source_snapshot_sha256: str,
    results: Mapping[tuple[str, str], CellResult],
) -> dict:
    """Deduplicate issues while retaining the union of their source evidence."""

    grouped: dict[tuple[object, ...], dict[str, object]] = {}
    refs: dict[tuple[object, ...], dict[str, dict]] = defaultdict(dict)
    for issue in diagnostics.issues:
        key = _issue_key(issue)
        grouped[key] = {
            "severity": issue.severity.value,
            "stage": issue.stage.value,
            "code": issue.code,
            "scenario_id": issue.scenario_id,
            "account_id": issue.account_id,
            "clause_id": issue.clause_id,
            "message": _redact(issue.message),
            "recoverable": issue.recoverable,
            "fallback_used": issue.fallback_used,
            "recommended_action": issue.recommended_action,
        }
        for reference in issue.source_refs:
            dumped = reference.model_dump(mode="json")
            refs[key][canonical_hash(dumped)] = dumped

    issues: list[dict] = []
    for key in sorted(grouped, key=lambda item: tuple(str(part or "") for part in item)):
        record = grouped[key]
        record["source_refs"] = [refs[key][item] for item in sorted(refs[key])]
        record["issue_id"] = canonical_hash(
            {"schema": "run_issue/v1", **record}
        )
        issues.append(record)

    affected_scenarios = {
        item["scenario_id"] for item in issues if item["scenario_id"] is not None
    }
    affected_cells = {
        (item["scenario_id"], item["clause_id"])
        for item in issues
        if item["scenario_id"] is not None and item["clause_id"] is not None
    }
    release_ready = all(cell.resolved for cell in results.values()) and not any(
        item["severity"] in {"ERROR", "FATAL"} for item in issues
    )
    return {
        "schema_version": "1",
        "run_id": run_id(source_snapshot_sha256),
        "summary": {
            "warnings": sum(item["severity"] == "WARNING" for item in issues),
            "errors": sum(item["severity"] in {"ERROR", "FATAL"} for item in issues),
            "affected_scenarios": len(affected_scenarios),
            "affected_cells": len(affected_cells),
            "release_ready": release_ready,
        },
        "issues": issues,
    }


def build_calculation_report(
    results: Mapping[tuple[str, str], CellResult],
    source_snapshot_sha256: str,
) -> dict:
    cells = []
    for (scenario_id, clause), cell in sorted(results.items()):
        cells.append(
            {
                "scenario_id": scenario_id,
                "clause_id": clause,
                "state": cell.state.value,
                "resolved": cell.resolved,
                "status": cell.status if cell.resolved else None,
                "raw": cell.raw,
                "actual": cell.actual if cell.resolved else None,
                "applicable": cell.applicable,
                "evidence_txn_id": cell.evidence_txn_id,
                "evidence_reason": cell.evidence_reason,
                "specification_id": cell.specification_id,
                "plan_id": cell.plan_id,
                "binding_snapshot_id": cell.binding_snapshot_id,
                "calculation_id": cell.calculation_id,
                "verification_id": cell.verification_id,
                "verification_passed": cell.verification_passed,
                "status_stable": cell.status_stable,
                "possible_actual_min": cell.possible_actual_min,
                "possible_actual_max": cell.possible_actual_max,
                "binding_states": dict(sorted(cell.binding_states.items())),
                "bindings": cell.binding_details,
                "execution_trace": cell.execution_trace,
                "verification_checks": cell.verification_checks,
                "evidence_flipping_txn_ids": cell.evidence_flipping_txn_ids,
                "issues": cell.issues,
                "notes": cell.notes,
            }
        )
    counts = {
        state: sum(item["state"] == state for item in cells)
        for state in ("calculated", "review_required", "unresolved", "error")
    }
    payload = {
        "schema_version": "1",
        "run_id": run_id(source_snapshot_sha256),
        "source_snapshot_sha256": source_snapshot_sha256,
        "summary": {"total": len(cells), **counts},
        "cells": cells,
    }
    payload["report_id"] = canonical_hash(
        {"schema": "calculation_report/v1", **payload}
    )
    return payload


def build_run_report(
    *,
    source_snapshot_sha256: str,
    calculation_report: dict,
    warnings_report: dict,
    artifact_hashes: Mapping[str, str],
    exit_code: int,
    exit_reason: str,
    model: str | None,
    telemetry: Mapping[str, int] | None = None,
) -> dict:
    payload = {
        "schema_version": "1",
        "run_id": run_id(source_snapshot_sha256),
        "source_snapshot_sha256": source_snapshot_sha256,
        "release_ready": warnings_report["summary"]["release_ready"],
        "exit_code": exit_code,
        "exit_reason": exit_reason,
        "model": model,
        "telemetry": dict(sorted((telemetry or {}).items())),
        "counts": calculation_report["summary"],
        "warning_summary": warnings_report["summary"],
        "artifacts": dict(sorted(artifact_hashes.items())),
    }
    payload["report_id"] = canonical_hash({"schema": "run_report/v1", **payload})
    return payload
