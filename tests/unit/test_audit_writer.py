from __future__ import annotations

import json
from decimal import Decimal

from covenant_agent.audit.writer import write_audit
from covenant_agent.calc.cells import CellResult


def test_audit_writer_consumes_the_canonical_cell_result(tmp_path):
    result = CellResult(
        scenario_id="X1",
        clause="6.1",
        status="BREACH",
        actual=Decimal("12.30"),
        evidence_txn_id="TXN-X1-0001",
        resolved=True,
        notes=["material_rounding_override"],
    )

    write_audit({("X1", "6.1"): result}, tmp_path)

    payload = json.loads((tmp_path / "X1.json").read_text(encoding="utf-8"))
    assert payload == {
        "6.1": {
            "status": "BREACH",
            "actual": "12.30",
            "evidence_txn_id": "TXN-X1-0001",
            "resolved": True,
            "notes": ["material_rounding_override"],
        }
    }
