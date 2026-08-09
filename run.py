#!/usr/bin/env python
"""Covenant compliance agent -- command line entry point.

Consumes only the documents, the transaction ledger, and the submission
template's key structure. It never reads the public answer key: that file,
if present in the input directory, is listed among the ignored inputs and
is only ever opened by ``calibration/score.py`` (see
tests/unit/test_no_gt_leakage.py).
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import sys
import traceback
from decimal import Decimal
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))

from covenant_agent.common.config import (  # noqa: E402
    AUDIT_OUTPUT_DIR,
    DATASET_DIR,
    ensure_cache_dirs,
)
from covenant_agent.audit.writer import write_audit  # noqa: E402
from covenant_agent.common.exceptions import CovenantAgentError  # noqa: E402
from covenant_agent.common.jsonio import dumps_decimal_json  # noqa: E402
from covenant_agent.covenants.llm_fallback import FallbackCompiler  # noqa: E402
from covenant_agent.pipeline import CellResult, run as run_pipeline  # noqa: E402
from covenant_agent.diagnostics import Diagnostics  # noqa: E402
from covenant_agent.ingestion.dataset import discover_dataset  # noqa: E402
from covenant_agent.sources.builders import build_source_snapshot  # noqa: E402
from covenant_agent.submission.generator import validate_submission_schema  # noqa: E402
from covenant_agent.reporting.artifacts import (  # noqa: E402
    build_calculation_report,
    build_run_report,
    build_warnings_report,
)
from covenant_agent.reporting.models import (  # noqa: E402
    IssueSeverity,
    IssueStage,
)


def _parse_args(argv: list[str] | None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=(
            "Inputs are found by content, not by filename, so pointing at a\n"
            "directory is normally enough:\n"
            "  run.py --input ./my-dataset\n"
            "Individual paths can still be given explicitly:\n"
            "  run.py --documents ./docs --ledger ./txns.csv --template ./tpl.json\n"
        ),
    )
    parser.add_argument(
        "--input",
        type=Path,
        default=DATASET_DIR,
        help="dataset root to scan recursively (default: %(default)s)",
    )
    parser.add_argument("--documents", type=Path, help="restrict PDF discovery to this directory")
    parser.add_argument("--ledger", type=Path, help="explicit ledger CSV path")
    parser.add_argument("--template", type=Path, help="explicit submission template JSON path")
    parser.add_argument("--output", type=Path, default=Path("submission.json"))
    parser.add_argument("--audit-dir", type=Path, default=AUDIT_OUTPUT_DIR)
    parser.add_argument("--report", type=Path, help="run report path (default: beside output)")
    parser.add_argument(
        "--warnings",
        type=Path,
        help="warnings report path (default: warnings.json beside output)",
    )
    parser.add_argument(
        "--calculation-report",
        type=Path,
        help="internal cell report path (default: calculation-report.json beside output)",
    )
    parser.add_argument(
        "--candidate-output",
        type=Path,
        help="template-complete candidate path (default: candidate-submission.json beside output)",
    )
    parser.add_argument(
        "--diagnostics",
        type=Path,
        help="write a diagnostics report of gaps (unclassified documents, uncompiled clauses)",
    )
    parser.add_argument("--team", default="covenant-agent")
    parser.add_argument("--contact-email", default="team@example.com")
    parser.add_argument(
        "--model",
        default=None,
        help=(
            "name of the AI model used to produce the answers. Leave unset: "
            "it is filled in automatically with whichever model actually "
            "read a clause, and stays null when none did -- covenants are "
            "parsed deterministically and every figure is arithmetic"
        ),
    )
    parser.add_argument(
        "--no-model-fallback",
        action="store_true",
        help=(
            "never call a cloud model, even when an API key is configured. "
            "The fallback is otherwise used only for covenant wordings the "
            "deterministic parser cannot compile"
        ),
    )
    parser.add_argument(
        "--overwrite",
        action="store_true",
        help="allow replacing an existing output file",
    )
    parser.add_argument(
        "--allow-unresolved-candidate",
        action="store_true",
        help="publish the candidate as submission even when release gates fail",
    )
    return parser.parse_args(argv)


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _write_atomic(path: Path, payload: str) -> None:
    """Write via a temporary sibling and rename, so an interrupted run
    never leaves a half-written file that looks like a valid submission.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(payload, encoding="utf-8")
    os.replace(temporary, path)


def _build_submission(
    template: dict,
    results: dict[tuple[str, str], CellResult],
    args: argparse.Namespace,
    *,
    require_resolved: bool = True,
) -> dict:
    answers: dict[str, dict] = {}
    for scenario_id, clauses in template["answers"].items():
        cells: dict[str, dict] = {}
        for clause in clauses:
            cell = results.get((scenario_id, clause))
            if cell is None:
                raise CovenantAgentError(
                    f"production results are missing template cell {scenario_id}.{clause}"
                )
            if require_resolved and not cell.resolved:
                raise CovenantAgentError(
                    f"template cell {scenario_id}.{clause} is not release-ready"
                )
            cells[clause] = {
                "status": cell.status,
                "actual": cell.actual,
                "evidence_txn_id": cell.evidence_txn_id,
            }
        answers[scenario_id] = cells
    return {
        "team": args.team,
        "contact_email": args.contact_email,
        "model": args.model,
        "answers": answers,
    }


def main(argv: list[str] | None = None) -> int:
    args = _parse_args(argv)
    ensure_cache_dirs()

    if args.output.exists() and not args.overwrite:
        print(f"refusing to overwrite existing {args.output} (pass --overwrite)")
        return 1

    artifact_parent = args.output.parent
    warnings_path = args.warnings or artifact_parent / "warnings.json"
    calculation_path = (
        args.calculation_report or artifact_parent / "calculation-report.json"
    )
    candidate_path = (
        args.candidate_output or artifact_parent / "candidate-submission.json"
    )
    report_path = args.report or artifact_parent / "run-report.json"
    paths = {args.output, warnings_path, calculation_path, candidate_path, report_path}
    if len(paths) != 5:
        print("artifact paths must be distinct")
        return 1

    try:
        dataset = discover_dataset(
            args.input,
            documents_dir=args.documents,
            ledger=args.ledger,
            template=args.template,
        )
        source_snapshot = build_source_snapshot(dataset)
    except CovenantAgentError as exc:
        print(f"dataset error: {exc}")
        return 1

    print(f"Input root: {dataset.root}")
    print(f"  ledger:    {dataset.ledger.relative_to(dataset.root)}")
    print(f"  template:  {dataset.template.relative_to(dataset.root)}")
    print(f"  documents: {len(dataset.documents)} PDF(s)")
    print(f"  ignored:   {len(dataset.ignored)} other file(s)")
    print(f"  source snapshot: {source_snapshot.semantic_sha256}")
    if source_snapshot.ledger.issues:
        print(
            f"  ledger warnings: {len(source_snapshot.ledger.issues)} invalid row(s) "
            "retained in source provenance"
        )

    template = json.loads(dataset.template.read_text(encoding="utf-8"))
    diagnostics = Diagnostics()
    fallback = FallbackCompiler.create(enabled=not args.no_model_fallback)
    print(
        "  model fallback: "
        + (
            " then ".join(f"{p.name}/{p.model}" for p in fallback.providers)
            if fallback.available
            else "off (no API key configured)"
        )
    )

    try:
        results = run_pipeline(
            dataset.documents,
            dataset.ledger,
            template["answers"],
            diagnostics,
            fallback,
            source_snapshot=source_snapshot,
        )
    except CovenantAgentError as exc:
        diagnostics.record_issue(
            severity=IssueSeverity.FATAL,
            stage=IssueStage.ORCHESTRATION,
            code="GLOBAL_PROCESSING_FAILURE",
            message=str(exc),
            recoverable=False,
            recommended_action="Correct the global input or configuration error and rerun.",
        )
        warnings = build_warnings_report(
            diagnostics,
            source_snapshot.semantic_sha256,
            {},
        )
        _write_atomic(warnings_path, dumps_decimal_json(warnings))
        print(f"processing error: {exc}")
        print(f"Wrote warnings to {warnings_path}")
        return 1
    except Exception as exc:
        diagnostics.record_issue(
            severity=IssueSeverity.FATAL,
            stage=IssueStage.ORCHESTRATION,
            code="INTERNAL_INVARIANT_FAILURE",
            message=f"{type(exc).__name__}: {exc}",
            recoverable=False,
            recommended_action="Inspect the traceback and correct the implementation invariant.",
        )
        warnings = build_warnings_report(
            diagnostics,
            source_snapshot.semantic_sha256,
            {},
        )
        _write_atomic(warnings_path, dumps_decimal_json(warnings))
        traceback.print_exc()
        print(f"Wrote warnings to {warnings_path}")
        return 1

    print()
    print(diagnostics.render())
    print()

    # The rules require naming the model when one is used. Declare exactly
    # the models that actually read a clause: claiming one that never ran
    # would be as false as hiding one that did.
    if args.model is None and diagnostics.models_used:
        args.model = ", ".join(diagnostics.models_used)

    candidate = _build_submission(
        template,
        results,
        args,
        require_resolved=False,
    )
    errors = validate_submission_schema(candidate, template)
    if errors:
        print("SCHEMA VALIDATION ERRORS:")
        for error in errors:
            print(f"  - {error}")
        return 1

    write_audit(results, args.audit_dir)
    print(f"Wrote audit records to {args.audit_dir}")

    unresolved = sorted(key for key, cell in results.items() if not cell.resolved)
    if unresolved:
        print(f"\n{len(unresolved)} unresolved cell(s): {unresolved}")

    if args.allow_unresolved_candidate:
        for (scenario_id, clause), cell in sorted(results.items()):
            if cell.resolved:
                continue
            diagnostics.record_issue(
                severity=IssueSeverity.WARNING,
                stage=IssueStage.PUBLICATION,
                code="UNRESOLVED_CANDIDATE_OVERRIDE",
                message="An unresolved internal cell was filled by the candidate policy.",
                scenario_id=scenario_id,
                clause_id=clause,
                fallback_used="competition_candidate_placeholder",
                recommended_action="Do not treat this candidate cell as a verified result.",
            )

    calculation_report = build_calculation_report(
        results,
        source_snapshot.semantic_sha256,
    )
    warnings_report = build_warnings_report(
        diagnostics,
        source_snapshot.semantic_sha256,
        results,
    )
    release_ready = bool(warnings_report["summary"]["release_ready"])
    exit_code = 0 if release_ready else 2
    exit_reason = "release_ready" if release_ready else "review_required"

    _write_atomic(candidate_path, dumps_decimal_json(candidate))
    _write_atomic(calculation_path, dumps_decimal_json(calculation_report))
    _write_atomic(warnings_path, dumps_decimal_json(warnings_report))
    print(f"Wrote candidate submission to {candidate_path}")
    print(f"Wrote calculation report to {calculation_path}")
    print(f"Wrote warnings to {warnings_path}")

    if release_ready or args.allow_unresolved_candidate:
        _write_atomic(args.output, dumps_decimal_json(candidate))
        print(f"Wrote submission to {args.output}")
    else:
        print("Submission withheld: one or more cells are not release-ready")

    if args.diagnostics:
        diagnostics.write(args.diagnostics)
        print(f"Wrote diagnostics to {args.diagnostics}")

    artifact_hashes = {
        "calculation_report": _sha256(calculation_path),
        "candidate_submission": _sha256(candidate_path),
        "warnings": _sha256(warnings_path),
    }
    if args.output.is_file() and (release_ready or args.allow_unresolved_candidate):
        artifact_hashes["submission"] = _sha256(args.output)
    run_report = build_run_report(
        source_snapshot_sha256=source_snapshot.semantic_sha256,
        calculation_report=calculation_report,
        warnings_report=warnings_report,
        artifact_hashes=artifact_hashes,
        exit_code=exit_code,
        exit_reason=exit_reason,
        model=args.model,
        telemetry={
            "model_requests": diagnostics.model_requests,
            "model_provider_calls": diagnostics.model_calls,
            "model_cache_hits": diagnostics.model_cache_hits,
            "model_rejections": len(diagnostics.model_rejections),
        },
    )
    _write_atomic(report_path, dumps_decimal_json(run_report))
    print(f"Wrote run report to {report_path}")

    return exit_code


if __name__ == "__main__":
    raise SystemExit(main())
