# DATA_MODEL.md — Covenant Compliance Agent

Canonical P1–P3 entities are frozen Pydantic v2 models. Temporary public-baseline dataclasses are
isolated behind compatibility adapters. **Every accepted canonical value carries provenance** so
it is auditable back to a document span, ledger row, or deterministic derivation.

See also: [PLAN.md](PLAN.md), [ARCHITECTURE.md](ARCHITECTURE.md), [COVENANT_DSL.md](COVENANT_DSL.md), [THREAT_MODEL.md](THREAT_MODEL.md).

---

## Source-of-truth hierarchy (strict)

1. **Effective credit agreement** — covenant *semantics* (metric, operator, threshold, period, exceptions, carve-outs).
2. **Financial statements / reports** — reported financial *figures* (e.g., Debt, EBITDA) when a covenant references them.
3. **Ledger** — transactions and their amounts.
4. **OCR** — an *extraction mechanism*, not a source of truth.
5. **LLM** — an *interpretation mechanism*, not a source of truth.
6. **Ground truth** — *test/calibration only*, never a production source.

When sources conflict, a versioned policy ranks them separately for each claim predicate. Equal-rank
disagreement is preserved as `CONFLICTED`; it is never resolved by input order. OCR and LLM remain
extraction mechanisms and cannot independently create authority.

## Canonical provenance (attached to every accepted fact and claim)

```
DocumentSpanReference {
  document_id, content_sha256, page_number, span_id
}

LedgerRowReference {
  ledger_sha256, source_row_number, source_row_sha256, observation_id, txn_id
}
```

---

## Entities

**Scenario** `{ scenario_id, account_id, borrower_ref, effective_contract_ref }`
— all fields runtime-derived; `scenario_id` from ledger txn prefixes.

**Borrower** `{ name, aliases[], account_ids[], documents[] }`
— identity assembled from documents; aliases capture name variants across docs.

**Account** `{ account_id, scenario_id }`
— 1:1 mapping, built from the ledger (each `account_id` ↔ exactly one `scenario_id`).

**Document** `{ doc_hash, path, type, pages, has_section6, reporting_period, entity_refs[], ocr_ref, provenance }`
— `type` from the classifier; `reporting_period` from surviving date anchors; `entity_refs` are `ACC-id`/name hits.

**Contract** `{ doc_ref, reporting_period, covenants[3], definitions{}, amendments[], is_effective }`
— `is_effective` iff `reporting_period` == ledger year; `definitions` is the resolved term map used by the semantic interpreter.

**Covenant (CovenantRule / DSL)** — full spec in [COVENANT_DSL.md](COVENANT_DSL.md).

**Transaction** `{ txn_id, scenario_id, date, account_id, counterparty, description, amount_raw, currency, amount_usd, category, category_provenance }`
— `scenario_id` from `txn_id` prefix; `amount_usd` = FX-converted; `category` from the taxonomy classifier.

**ConceptDefinition** `{ concept_id, version, value_type, temporal_type, sign_semantics,
aggregation, required_dimensions, allowed_scopes }` — entries live in a versioned registry;
covenant-local derived measures do not become global enum members.

**FactRecord** `{ fact_id, concept_id, typed_value|null, presence, dimensions, source_refs[],
validation_state, extractor }` — presence explicitly distinguishes `OBSERVED`, `VERIFIED_ZERO`,
and `MISSING`; validated non-missing facts require canonical provenance.

**AdjustmentEvent** `{ event_id, kind, account_id, source_refs[], target_txn_id?, counterparty?,
amount?, from_concept_id?, to_concept_id?, period?, validation_state }` — document corrections are
immutable events, never mutations of source ledger observations. Validation state participates in
the event's content identity.

**AuthorityClaim** `{ claim_id, assertion_id, assertion_key, value_sha256, predicate, account_id,
period, document metadata, source_identity_validated, account_scope_validated, source_refs[] }` —
resolved independently under the versioned claim-authority policy. Equal-authority disagreement
produces `CONFLICTED`, not arbitrary choice.

**FactSnapshot** `{ snapshot_id, source_snapshot_sha256, registry, facts[] }` — contains only typed,
registry-valid facts. Claim resolution filters accepted assertions into the calculation-facing
snapshot while retaining all decisions for diagnostics and later warning artifacts.

**Evidence** `{ covenant_ref, operation, candidate_txn_id, baseline_verdict, counterfactual_verdict, causal_delta, unique }`
— see the counterfactual model in [COVENANT_DSL.md](COVENANT_DSL.md).

**ValidationResult** `{ cell, checks[], confidence, status: OK|LOW_CONFIDENCE|UNRESOLVED }`
— `checks` records each gate (schema, anchor reconcile, A/B agreement, range).

**AuditRecord** `{ scenario, clause, dsl, in_scope_txn_ids[], categories{}, components[], fx_applied, actual, status, evidence, ab_agreement, validations[] }`
— **verifiable facts only; no chain-of-thought.** Written as one JSON per scenario under `audit/`.

---

## Category taxonomy (extensible, semantics-derived)

Categories are derived from covenant language, transaction descriptions, counterparties, accounting semantics, and document definitions — **not** engineered to fit the 36 public cells (GT only validates coverage). The taxonomy is a small hierarchy, e.g.:

```
operating:  payroll · taxes · utilities · insurance · rent_lease · marketing · professional_services · maintenance
financing:  interest · loan_principal · restricted_payments (dividends/buybacks) · subordinated
investing:  capex (equipment/property) · disposals
adjustments: refunds_credits · corrections · intercompany
revenue:    sales_settlement · rebates_received · deposits_returned
```

Each transaction gets exactly one primary category (with provenance). New categories may be added without touching covenant-evaluation code; the DSL references categories by **semantic name**, never by transaction id.
