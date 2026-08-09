"""Canonical snapshots remain semantic under harmless input mutations."""

from __future__ import annotations

import json

from covenant_agent.ingestion.dataset import discover_dataset
from covenant_agent.sources.builders import build_source_snapshot

HEADER = "txn_id,date,account_id,counterparty,description,amount,currency\n"
ROWS = (
    "TXN-X1-0001,2025-01-01,ACC-1001,Acme,A,-100.00,USD\n",
    "TXN-X1-0002,2025-01-02,ACC-1001,Acme,B,25.0,USD\n",
)


def _template(*, reversed_keys: bool) -> str:
    cell = {"status": None, "actual": None, "evidence_txn_id": None}
    payload = {
        "team": "",
        "contact_email": "",
        "model": "",
        "answers": {"X1": {"6.1": cell}},
    }
    if reversed_keys:
        payload = dict(reversed(tuple(payload.items())))
        return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    return json.dumps(payload, ensure_ascii=False, indent=2)


def _corpus(root, *, renamed: bool, reversed_rows: bool, reversed_json: bool):
    document_dir = root / ("nested" if renamed else "documents")
    document_dir.mkdir(parents=True)
    names = ("renamed-z.pdf", "renamed-a.pdf") if renamed else ("a.pdf", "b.pdf")
    (document_dir / names[0]).write_bytes(b"%PDF-1.4 document-one")
    (document_dir / names[1]).write_bytes(b"%PDF-1.4 document-two")
    rows = tuple(reversed(ROWS)) if reversed_rows else ROWS
    (root / ("transactions-renamed.csv" if renamed else "ledger.csv")).write_text(
        HEADER + "".join(rows), encoding="utf-8"
    )
    (root / ("shape-renamed.json" if renamed else "template.json")).write_text(
        _template(reversed_keys=reversed_json), encoding="utf-8"
    )


def test_snapshot_semantics_survive_renames_and_source_reordering(tmp_path):
    first_root = tmp_path / "first"
    second_root = tmp_path / "second"
    _corpus(first_root, renamed=False, reversed_rows=False, reversed_json=False)
    _corpus(second_root, renamed=True, reversed_rows=True, reversed_json=True)

    first = build_source_snapshot(discover_dataset(first_root))
    second = build_source_snapshot(discover_dataset(second_root))

    assert first.semantic_sha256 == second.semantic_sha256
    assert first.content_sha256 != second.content_sha256
    assert [document.document_id for document in first.documents] == [
        document.document_id for document in second.documents
    ]
    assert sorted(item.observation_id for item in first.ledger.observations) == sorted(
        item.observation_id for item in second.ledger.observations
    )


def test_identical_document_bytes_are_one_semantic_document_with_aliases(tmp_path):
    root = tmp_path / "corpus"
    root.mkdir()
    (root / "a.pdf").write_bytes(b"%PDF-1.4 duplicate")
    (root / "b.pdf").write_bytes(b"%PDF-1.4 duplicate")
    (root / "ledger.csv").write_text(HEADER + ROWS[0], encoding="utf-8")
    (root / "template.json").write_text(_template(reversed_keys=False), encoding="utf-8")

    snapshot = build_source_snapshot(discover_dataset(root))

    assert len(snapshot.documents) == 1
    assert snapshot.documents[0].relative_paths == ("a.pdf", "b.pdf")
