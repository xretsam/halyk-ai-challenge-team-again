# ARCHITECTURE.md — Covenant Compliance Agent

A deterministic calculation pipeline. Covenant structure first comes from a
compositional parser over the contract text, and every figure comes from exact
decimal arithmetic over claim-resolved ledger facts plus the adjustments the
authoritative documents disclose. An optional model may propose structure for
an otherwise unparsed clause, but it cannot supply facts, figures, authority,
status, or executable logic.

Companion documents: [PLAN.md](PLAN.md) · [DATA_MODEL.md](DATA_MODEL.md) ·
[COVENANT_DSL.md](COVENANT_DSL.md) · [THREAT_MODEL.md](THREAT_MODEL.md)

---

## Stages

```
documents/*.pdf ──► ingestion ──► native pages + page-local OCR fallback
                                        │
                                        ▼
                          document catalog (compound-signal type + lifecycle)
                                        │
                                        ▼
                    agreement selection + claim authority
                        ├─ covenant terms → one current loan agreement
                        └─ all fact claims → predicate-specific authority
                                        │
        ┌───────────────────────────────┴──────────────────────────────┐
        ▼                                                              ▼
 covenant specification                                    typed fact proposals
 segmentation → source coverage → local definitions → AST     reclassifications,
                                                              off-ledger amounts,
                                                              resolved amounts,
                                                              period cut-offs,
                                                              FX settlements,
                                                              one-off items,
                                                              KYC scopes
                                                                    │
                                                       claim-level resolution
                                                                    │
                                                    validated fact snapshot +
                                                    immutable adjustment events
        └───────────────────────────────┬──────────────────────────────┘
                                        ▼
 master_ledger.csv ──► explicit FactQuery binder + complete row dispositions
                                        ▼
                     immutable bound execution plan
                                        ▼
                 closed Decimal runtime → execution trace
                                        ▼
              unique evidence + independent verification
                                        ▼
 candidate + calculation report + warnings + gated submission
```

## Components

| Module | Responsibility |
|---|---|
| `ingestion/` | discover PDFs, retain native spans, selectively OCR sparse pages with content-hash cache |
| `documents/ocr_text.py` | OCR script canonicalization (Cyrillic/Latin confusables) |
| `documents/doctype.py` | compound-signal type + lifecycle classification |
| `documents/facts.py` | compatibility extraction of document assertions |
| `sources/` | canonical document spans, ledger rows, hashes, and provenance pointers |
| `facts/` | typed values, concept registry, fact snapshots, and immutable adjustment events |
| `ingestion/catalog.py` | page-aware OCR catalog construction |
| `resolve/authority.py` | account candidates and current covenant-agreement selection |
| `resolve/claims.py` | typed relations and versioned claim-level authority resolution |
| `facts/extraction.py` | compatibility extraction followed by claim resolution |
| `covenants/compilation.py` | clause segmentation and semantic-specification boundary |
| `covenants/specification.py` | source coverage, local definitions, closed typed expressions |
| `covenants/proposals.py` | validation boundary for generic model proposals |
| `covenants/section_locator.py` | locate the financial-covenants article |
| `covenants/parser.py` | clause splitting + compositional formula parsing |
| `binding/` | FactQuery contracts, candidate dispositions, and frozen execution plans |
| `ledger/metrics.py` | anchored statement-caption classification |
| `calc/engine.py` | temporary public-metric compatibility adapter used only by the binder |
| `runtime/` | pure closed-AST Decimal evaluator and typed execution trace |
| `evidence/runtime.py` | unique counterfactual evidence over frozen bindings |
| `verify/runtime.py` | independent identity, binding, arithmetic, and decision reconstruction |
| `reporting/` | deterministic warning, calculation, and run artifacts |
| `calc/cells.py` | adapter from P4-P7 artifacts to internal cell state |
| `pipeline.py` | the single production orchestrator |
| `calibration/` *(outside `src/`)* | accuracy measurement against the answer key |

## Three ideas the design rests on

**1. Anchored classification.** The ledger mixes audited statement line
items with a large volume of operational noise. A row contributes to a
metric only when its description is an undecorated statement caption *and*
matches an accounting-semantic pattern. Noise rows carry a site/period
suffix and never qualify.

**2. Authority applies to claims, not whole documents.** Captions,
related-party membership, materiality floors, cut-offs and FX rates remain
independent assertions. Each is scope-checked and resolved under a versioned
policy, so one conflict cannot suppress unrelated valid claims from the same
source. The ledger supplies signed source amounts and neither layer silently
overrides the other's role.

**3. Compile, bind, then execute.** The compiler describes the covenant and
the fact layer describes the evidence. The binder freezes their connection;
the evaluator cannot read documents, classify rows, invoke a model, or add a
fact while calculating.

**4. Fail closed and continue locally.** Unparsed clauses, missing facts,
ambiguous authority, and zero denominators become explicit cell issues in
`warnings.json`; unaffected cells continue. A submission is withheld unless
all cells calculate and verify or the operator explicitly requests a candidate
override.

## Failure boundaries

| Stage | Failure | Behaviour |
|---|---|---|
| OCR | page unreadable | page warning recorded; native/other pages and documents continue |
| Authority | 0 or >1 candidates | purpose unresolved + warning |
| Claim authority | stale, foreign, unsupported, or conflicting assertion | reject that claim; retain decision and continue unrelated claims |
| Parser | unknown clause structure | cell marked unresolved |
| Evaluation | missing metric / zero denominator | cell marked unresolved |
| Evidence | zero or several flipping rows | `evidence_txn_id = null` |

## Trust boundaries

- **Untrusted:** all document content (including OCR output) and ledger
  free text. Treated as data, never as instructions.
- **Trusted:** the deterministic parsers, the AST evaluator, and the
  ledger's structured numeric fields.
- **Out of band:** `ground_truth.json` — read only by `calibration/`, never
  reachable from `src/` (enforced by test).

## Numeric policy

`Decimal` end to end. Amounts parse from the CSV as `Decimal`, adjustments
and FX rates stay exact, and the reported figure is rounded once at the
end with `ROUND_HALF_UP`. Where the exact and rounded values fall on
opposite sides of a threshold, the reported value governs unless rounding
moved the figure by at least the official 5% tolerance, in which case the
exact comparison stands; both are recorded.
