"""Write calculation-facing audit records without model reasoning."""

from __future__ import annotations

import json
import os
from pathlib import Path

from covenant_agent.calc.cells import CellResult


def write_audit(
    results: dict[tuple[str, str], CellResult],
    output_dir: Path,
) -> None:
    output_dir.mkdir(parents=True, exist_ok=True)

    by_scenario: dict[str, dict] = {}
    for (scenario_id, clause), result in results.items():
        by_scenario.setdefault(scenario_id, {})[clause] = {
            "status": result.status,
            "actual": str(result.actual),
            "evidence_txn_id": result.evidence_txn_id,
            "resolved": result.resolved,
            "notes": result.notes,
        }

    for scenario_id, clauses in by_scenario.items():
        path = output_dir / f"{scenario_id}.json"
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(clauses, indent=2, ensure_ascii=False),
            encoding="utf-8",
        )
        os.replace(temporary, path)
