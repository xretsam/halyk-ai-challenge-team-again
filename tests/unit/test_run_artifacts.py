"""P8 warning/publication contracts are deterministic and non-secret."""

from __future__ import annotations

from covenant_agent.calc.cells import unresolved_cell
from covenant_agent.diagnostics import Diagnostics
from covenant_agent.reporting.artifacts import (
    build_calculation_report,
    build_warnings_report,
)
from covenant_agent.reporting.models import IssueSeverity, IssueStage


def test_warning_contract_deduplicates_redacts_and_reconciles_summary():
    diagnostics = Diagnostics()
    for _ in range(2):
        diagnostics.record_issue(
            severity=IssueSeverity.WARNING,
            stage=IssueStage.BINDING,
            code="MISSING_REQUIRED_FACT",
            message="token sk-example-secret-123456 at /home/person/private/file",
            scenario_id="X1",
            account_id="A1",
            clause_id="6.1",
            recommended_action="Review the source.",
        )
    results = {("X1", "6.1"): unresolved_cell("X1", "6.1", "missing")}

    first = build_warnings_report(diagnostics, "a" * 64, results)
    second = build_warnings_report(diagnostics, "a" * 64, results)

    assert first == second
    assert len(first["issues"]) == 1
    assert "sk-example" not in first["issues"][0]["message"]
    assert "/home/person" not in first["issues"][0]["message"]
    assert first["summary"] == {
        "warnings": 1,
        "errors": 0,
        "affected_scenarios": 1,
        "affected_cells": 1,
        "release_ready": False,
    }


def test_calculation_report_keeps_unresolved_values_internal_and_null():
    results = {("X1", "6.1"): unresolved_cell("X1", "6.1", "missing")}

    report = build_calculation_report(results, "a" * 64)

    assert report["summary"]["unresolved"] == 1
    assert report["cells"][0]["status"] is None
    assert report["cells"][0]["actual"] is None
