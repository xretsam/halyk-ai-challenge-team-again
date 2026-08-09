"""Recoverable document/cell failures stay visible and locally contained."""

from __future__ import annotations

from covenant_agent.common.exceptions import CovenantAgentError, DocumentExtractionError
from covenant_agent.diagnostics import Diagnostics
from covenant_agent.documents.doctype import DocType, Lifecycle
from covenant_agent.ingestion import catalog as catalog_module
from covenant_agent.ingestion.catalog import build_document_catalog
from covenant_agent.ingestion.discover import hash_file
from covenant_agent.pipeline import run
from covenant_agent.resolve.authority import CatalogedDocument
from covenant_agent.sources.builders import document_with_text_pages
from covenant_agent.sources.models import DocumentSource, ExtractionMethod


def _agreement(text: str, path, account_id: str = "ACC-1001") -> CatalogedDocument:
    identity = hash_file(path)
    source = document_with_text_pages(
        DocumentSource(
            document_id=identity,
            content_sha256=identity,
            relative_paths=(path.name,),
            byte_size=path.stat().st_size,
        ),
        (text,),
        ExtractionMethod.NATIVE_TEXT,
    )
    return CatalogedDocument(
        path=path,
        content_hash=identity,
        doc_type=DocType.LOAN_AGREEMENT,
        lifecycle=Lifecycle.CURRENT,
        accounts=(account_id,),
        audit_report_ids=(),
        reporting_year=2025,
        text=text,
        source_document=source,
    )


def test_unsupported_clause_does_not_prevent_another_cell(monkeypatch, tmp_path):
    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "txn_id,date,account_id,counterparty,description,amount,currency\n"
        "TXN-X1-0001,2025-02-01,ACC-1001,A,Purchase of equipment,-50,USD\n",
        encoding="utf-8",
    )
    document = tmp_path / "agreement.pdf"
    document.write_bytes(b"synthetic agreement")
    text = (
        "Статья 6 — Финансовые ковенанты\n"
        "Пункт 6.1. Капитальные затраты не должны превышать $100.00.\n"
        "Пункт 6.2. Заёмщик должен поддерживать удовлетворительное качество.\n"
        "Статья 7 — Прочие обязательства\n"
    )
    catalog = [_agreement(text, document)]
    monkeypatch.setattr(
        "covenant_agent.pipeline.build_document_catalog",
        lambda *_args, **_kwargs: catalog,
    )
    diagnostics = Diagnostics()

    results = run(
        (document,),
        ledger,
        {"X1": {"6.1": {}, "6.2": {}}},
        diagnostics=diagnostics,
    )

    assert results[("X1", "6.1")].resolved
    assert not results[("X1", "6.2")].resolved
    assert any(
        issue.code == "COVENANT_SPECIFICATION_UNAVAILABLE"
        and issue.clause_id == "6.2"
        for issue in diagnostics.issues
    )


def test_document_extraction_failure_calls_structured_issue_boundary(
    monkeypatch, tmp_path
):
    document = tmp_path / "broken.pdf"
    document.write_bytes(b"not a usable PDF")
    monkeypatch.setattr(catalog_module, "native_text_pages", lambda *_args: ())
    monkeypatch.setattr(
        catalog_module,
        "ocr_page",
        lambda *_args: (_ for _ in ()).throw(DocumentExtractionError("corrupt PDF")),
    )
    seen = []

    catalog = build_document_catalog(
        (document,),
        on_document_error=lambda document_id, message: seen.append(
            (document_id, message)
        ),
    )

    assert catalog == []
    assert len(seen) == 1
    assert seen[0][0] == hash_file(document)
    assert "corrupt PDF" in seen[0][1]


def test_scenario_domain_failure_does_not_stop_sibling_scenario(monkeypatch, tmp_path):
    ledger = tmp_path / "ledger.csv"
    ledger.write_text(
        "txn_id,date,account_id,counterparty,description,amount,currency\n"
        "TXN-X1-0001,2025-02-01,ACC-1001,A,Purchase of equipment,-50,USD\n"
        "TXN-X2-0001,2025-02-01,ACC-1002,B,Purchase of equipment,-60,USD\n",
        encoding="utf-8",
    )
    text = (
        "Статья 6 — Финансовые ковенанты\n"
        "Пункт 6.1. Капитальные затраты не должны превышать $100.00.\n"
        "Статья 7 — Прочие обязательства\n"
    )
    first = tmp_path / "first.pdf"
    second = tmp_path / "second.pdf"
    first.write_bytes(b"first synthetic agreement")
    second.write_bytes(b"second synthetic agreement")
    monkeypatch.setattr(
        "covenant_agent.pipeline.build_document_catalog",
        lambda *_args, **_kwargs: [
            _agreement(text, first, "ACC-1001"),
            _agreement(text, second, "ACC-1002"),
        ],
    )
    from covenant_agent import pipeline as pipeline_module

    original = pipeline_module.build_resolved_facts

    def fail_one(*args, scenario_id, **kwargs):
        if scenario_id == "X1":
            raise CovenantAgentError("scenario source cannot be resolved")
        return original(*args, scenario_id=scenario_id, **kwargs)

    monkeypatch.setattr(pipeline_module, "build_resolved_facts", fail_one)
    diagnostics = Diagnostics()

    results = run(
        (first, second),
        ledger,
        {"X1": {"6.1": {}}, "X2": {"6.1": {}}},
        diagnostics=diagnostics,
    )

    assert not results[("X1", "6.1")].resolved
    assert results[("X2", "6.1")].resolved
    assert any(
        issue.code == "SCENARIO_PROCESSING_FAILED"
        and issue.scenario_id == "X1"
        for issue in diagnostics.issues
    )
