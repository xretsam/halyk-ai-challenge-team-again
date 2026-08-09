from __future__ import annotations

from argparse import Namespace
from decimal import Decimal

import pytest

from covenant_agent.common.exceptions import CovenantAgentError
from covenant_agent.pipeline import CellResult
from covenant_agent.submission.generator import validate_submission_schema
from run import _build_submission


def _args() -> Namespace:
    return Namespace(team="team", contact_email="team@example.com", model=None)


def test_production_submission_retains_decimal_actual():
    template = {"answers": {"X1": {"6.1": {}}}}
    cell = CellResult(
        scenario_id="X1",
        clause="6.1",
        status="COMPLIANT",
        actual=Decimal("123456789.01"),
        evidence_txn_id=None,
        resolved=True,
    )

    submission = _build_submission(template, {("X1", "6.1"): cell}, _args())

    assert submission["answers"]["X1"]["6.1"]["actual"] == Decimal("123456789.01")
    assert not validate_submission_schema(submission, template)


def test_production_submission_refuses_a_missing_template_cell():
    template = {"answers": {"X1": {"6.1": {}}}}

    with pytest.raises(CovenantAgentError, match="missing template cell X1.6.1"):
        _build_submission(template, {}, _args())


def test_production_submission_refuses_an_unresolved_cell_without_override():
    template = {"answers": {"X1": {"6.1": {}}}}
    unresolved = CellResult(
        scenario_id="X1",
        clause="6.1",
        status="COMPLIANT",
        actual=Decimal("0"),
        evidence_txn_id=None,
        resolved=False,
    )

    with pytest.raises(CovenantAgentError, match="not release-ready"):
        _build_submission(template, {("X1", "6.1"): unresolved}, _args())

    candidate = _build_submission(
        template,
        {("X1", "6.1"): unresolved},
        _args(),
        require_resolved=False,
    )
    assert candidate["answers"]["X1"]["6.1"]["actual"] == Decimal("0")
