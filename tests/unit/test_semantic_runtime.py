"""P4-P7 contracts over formulas that do not require evaluator changes."""

from __future__ import annotations

from datetime import date
from decimal import Decimal

import pytest

from covenant_agent.covenants import llm_fallback
from covenant_agent.binding.binder import bind_specification
from covenant_agent.binding.models import BindingState
from covenant_agent.covenants.ast import Comparator
from covenant_agent.covenants.specification import (
    ClauseCoverage,
    DefinitionRefExpr,
    DivideExpr,
    InputExpr,
    LocalDefinition,
    RuntimeUnit,
    SpecificationOrigin,
    SubtractExpr,
    make_specification,
)
from covenant_agent.covenants.proposals import (
    ProposalRejected,
    build_specification_proposal,
)
from covenant_agent.covenants.llm_fallback import FallbackCompiler
from covenant_agent.evidence.runtime import find_runtime_evidence
from covenant_agent.facts.extraction import build_resolved_facts
from covenant_agent.facts.registry import default_registry
from covenant_agent.resolve.authority import AuthorityBundle
from covenant_agent.runtime.evaluator import execute_plan
from covenant_agent.runtime.models import CalculationState
from covenant_agent.sources.builders import (
    document_with_text_pages,
    load_ledger_source,
)
from covenant_agent.sources.hashing import sha256_text
from covenant_agent.sources.location import all_span_references
from covenant_agent.sources.models import DocumentSource, ExtractionMethod
from covenant_agent.llm.cloud import Provider
from covenant_agent.verify.runtime import verify_execution

START = date(2025, 1, 1)
END = date(2025, 12, 31)


def _source(text: str) -> DocumentSource:
    identity = sha256_text(text)
    document = DocumentSource(
        document_id=identity,
        content_sha256=identity,
        relative_paths=("synthetic.pdf",),
        byte_size=len(text.encode()),
    )
    return document_with_text_pages(
        document,
        (text,),
        ExtractionMethod.NATIVE_TEXT,
    )


def _spec(text: str, expression, threshold: str, *, definitions=(), unit=RuntimeUnit.NUMBER):
    source = _source(text)
    return make_specification(
        clause="6.1",
        expression=expression,
        comparator=Comparator.LE,
        threshold=Decimal(threshold),
        unit=unit,
        period_start=START,
        period_end=END,
        coverage=tuple(
            ClauseCoverage(
                source_ref=reference,
                disposition="covered",
                reason="synthetic_test_clause",
            )
            for reference in all_span_references(source)
        ),
        origin=SpecificationOrigin.DETERMINISTIC,
        registry=default_registry(),
        source_document_id=source.document_id,
        source_text=text,
        definitions=definitions,
    )


def _resolved(tmp_path, rows: str):
    path = tmp_path / "ledger.csv"
    path.write_text(
        "txn_id,date,account_id,counterparty,description,amount,currency\n" + rows,
        encoding="utf-8",
    )
    ledger = load_ledger_source(path)
    facts = build_resolved_facts(
        AuthorityBundle(account_id="ACC-1001"),
        ledger.observations,
        scenario_id="X1",
        period_start=START,
        period_end=END,
        source_snapshot_sha256="a" * 64,
    )
    return ledger, facts


def test_unseen_local_definition_binds_and_executes_without_runtime_changes(tmp_path):
    ledger, facts = _resolved(
        tmp_path,
        "TXN-X1-0001,2025-02-01,ACC-1001,A,Sales settlement,1000,USD\n"
        "TXN-X1-0002,2025-03-01,ACC-1001,B,Operating and maintenance expenses,-200,USD\n"
        "TXN-X1-0003,2025-04-01,ACC-1001,C,Purchase of equipment,-400,USD\n",
    )
    definitions = (
        LocalDefinition(
            definition_id="local.ebitda",
            expression=SubtractExpr(
                minuend=InputExpr(concept_id="revenue"),
                subtrahend=InputExpr(concept_id="operating_expenses"),
            ),
        ),
    )
    specification = _spec(
        "Capital expenditure divided by local EBITDA must not exceed 0.60.",
        DivideExpr(
            numerator=InputExpr(concept_id="capital_expenditures"),
            denominator=DefinitionRefExpr(definition_id="local.ebitda"),
        ),
        "0.60",
        definitions=definitions,
    )

    plan = bind_specification(specification, facts, ledger.observations)
    result = execute_plan(plan)
    verification = verify_execution(plan, result, facts)

    assert {binding.state for binding in plan.binding_snapshot.bindings} == {
        BindingState.BOUND
    }
    assert result.state is CalculationState.CALCULATED
    assert result.raw == Decimal("0.5")
    assert result.compliant is True
    assert verification.passed


def test_semantic_gate_rejects_invented_concept_unanchored_number_and_cycle():
    with pytest.raises(ValueError, match="unregistered concept"):
        _spec(
            "Unknown measure must not exceed 10.",
            InputExpr(concept_id="invented.private_metric"),
            "10",
            unit=RuntimeUnit.MONEY,
        )
    with pytest.raises(ValueError, match="not anchored"):
        _spec(
            "Capital expenditure must not exceed 10.",
            InputExpr(concept_id="capital_expenditures"),
            "11",
            unit=RuntimeUnit.MONEY,
        )
    cyclic = (
        LocalDefinition(
            definition_id="local.a",
            expression=DefinitionRefExpr(definition_id="local.b"),
        ),
        LocalDefinition(
            definition_id="local.b",
            expression=DefinitionRefExpr(definition_id="local.a"),
        ),
    )
    with pytest.raises(ValueError, match="cyclic"):
        _spec(
            "Capital expenditure must not exceed 10.",
            InputExpr(concept_id="capital_expenditures"),
            "10",
            definitions=cyclic,
            unit=RuntimeUnit.MONEY,
        )


def test_generic_model_proposal_accepts_new_composition_but_not_new_primitive():
    text = "Local EBITDA is revenue less operating expense; ratio cap is 0.75."
    source = _source(text)
    proposal = {
        "comparator": "<=",
        "threshold": "0.75",
        "unit": "number",
        "definitions": [
            {
                "definition_id": "local.ebitda",
                "expression": {
                    "op": "subtract",
                    "minuend": {"op": "input", "concept_id": "revenue"},
                    "subtrahend": {
                        "op": "input",
                        "concept_id": "operating_expenses",
                    },
                },
            }
        ],
        "expression": {
            "op": "divide",
            "numerator": {"op": "input", "concept_id": "capital_expenditures"},
            "denominator": {"op": "definition", "definition_id": "local.ebitda"},
        },
        "applicability": None,
    }

    specification = build_specification_proposal(
        proposal,
        clause="6.1",
        clause_text=text,
        period_start=START,
        period_end=END,
        source_document=source,
        registry=default_registry(),
    )
    assert specification.origin is SpecificationOrigin.MODEL_PROPOSAL
    assert specification.definitions[0].definition_id == "local.ebitda"

    invented = {
        **proposal,
        "expression": {"op": "input", "concept_id": "model.invented_fact"},
        "unit": "money",
    }
    with pytest.raises(ProposalRejected, match="unregistered concept"):
        build_specification_proposal(
            invented,
            clause="6.1",
            clause_text=text,
            period_start=START,
            period_end=END,
            source_document=source,
            registry=default_registry(),
        )


def test_unparsed_family_can_recover_through_generic_fallback(monkeypatch):
    text = (
        "Пункт 6.1. Совокупный объём капитальных вложений Заёмщика "
        "ограничивается величиной 500 долларов США."
    )
    proposal = {
        "comparator": "<=",
        "threshold": "500",
        "unit": "money",
        "definitions": [],
        "expression": {"op": "input", "concept_id": "capital_expenditures"},
        "applicability": None,
    }
    monkeypatch.setattr(llm_fallback, "complete_json", lambda *_args, **_kwargs: proposal)
    monkeypatch.setattr(llm_fallback, "cached_json", lambda _key, compute: compute())
    compiler = FallbackCompiler(
        providers=[Provider("stub", "semantic-stub", "not-logged")]
    )
    source = _source(text)

    specification = compiler.compile_specification(
        "6.1",
        text,
        START,
        END,
        source,
        default_registry(),
    )

    assert specification is not None
    assert specification.origin is SpecificationOrigin.MODEL_PROPOSAL
    assert compiler.calls_made == 1
    assert compiler.models_used == {"semantic-stub"}


def test_missing_matching_amount_is_not_silently_bound_as_zero(tmp_path):
    ledger, facts = _resolved(
        tmp_path,
        "TXN-X1-0001,2025-02-01,ACC-1001,A,Purchase of equipment,,USD\n",
    )
    specification = _spec(
        "Capital expenditure must not exceed 10.",
        InputExpr(concept_id="capital_expenditures"),
        "10",
        unit=RuntimeUnit.MONEY,
    )

    plan = bind_specification(specification, facts, ledger.observations)
    result = execute_plan(plan)

    assert plan.binding_snapshot.bindings[0].state is BindingState.MISSING
    assert plan.binding_snapshot.bindings[0].value is None
    assert result.state is CalculationState.UNRESOLVED
    assert result.issues[0].code == "INPUT_MISSING"


def test_zero_denominator_is_a_typed_cell_issue(tmp_path):
    ledger, facts = _resolved(
        tmp_path,
        "TXN-X1-0001,2025-02-01,ACC-1001,A,Sales settlement,100,USD\n"
        "TXN-X1-0002,2025-03-01,ACC-1001,B,Operating and maintenance expenses,-100,USD\n"
        "TXN-X1-0003,2025-04-01,ACC-1001,C,Purchase of equipment,-20,USD\n",
    )
    specification = _spec(
        "Capital expenditure divided by EBITDA must not exceed 2.",
        DivideExpr(
            numerator=InputExpr(concept_id="capital_expenditures"),
            denominator=SubtractExpr(
                minuend=InputExpr(concept_id="revenue"),
                subtrahend=InputExpr(concept_id="operating_expenses"),
            ),
        ),
        "2",
    )

    result = execute_plan(bind_specification(specification, facts, ledger.observations))

    assert result.state is CalculationState.UNRESOLVED
    assert result.issues[0].code == "ZERO_DENOMINATOR"


def test_evidence_requires_a_unique_counterfactual_and_verifier_catches_mutation(tmp_path):
    ledger, facts = _resolved(
        tmp_path,
        "TXN-X1-0001,2025-02-01,ACC-1001,A,Purchase of equipment,-400,USD\n",
    )
    specification = _spec(
        "Capital expenditure must not exceed 300.",
        InputExpr(concept_id="capital_expenditures"),
        "300",
        unit=RuntimeUnit.MONEY,
    )
    plan = bind_specification(specification, facts, ledger.observations)
    calculation = execute_plan(plan)

    evidence = find_runtime_evidence(plan, calculation)
    assert evidence.evidence_txn_id == "TXN-X1-0001"
    assert evidence.reason == "unique_counterfactual_flip"
    assert verify_execution(plan, calculation, facts).passed

    binding = plan.binding_snapshot.bindings[0]
    changed_query = binding.query.model_copy(update={"currency": "EUR"})
    changed_binding = binding.model_copy(update={"query": changed_query})
    changed_snapshot = plan.binding_snapshot.model_copy(
        update={"bindings": (changed_binding,)}
    )
    changed_plan = plan.model_copy(update={"binding_snapshot": changed_snapshot})
    verification = verify_execution(changed_plan, calculation, facts)

    assert not verification.passed
    assert not next(
        check for check in verification.checks if check.name == "binding_identities"
    ).passed
