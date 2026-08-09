# PLAN.md — Covenant Compliance Agent

## Objective and current status

Build an agent that reads dirty financial PDFs and a signed transaction ledger and, for every
template covenant of every borrower, produces:

- `status`: `COMPLIANT` or `BREACH`;
- `actual`: the positive value of the constrained measure, rounded to at most two decimals;
- `evidence_txn_id`: the single transaction that counterfactually determines the result, or
  `null`.

The checked-in public candidate scores 36/36. That result is a regression baseline, not evidence
that the current fixed metric catalogue covers the private dataset.

**Status:** P0-P9 complete. The final offline public-corpus rehearsal calculated and independently
verified all 36 cells, scored 36/36, and produced byte-identical artifacts on two consecutive runs.

Priority order:

1. Accuracy and correct status.
2. Accurate `actual` values.
3. Deterministic, source-bound calculation.
4. Complete processing and visible failure isolation.
5. Auditability, security, and reproducibility.

Companion documents: [ARCHITECTURE.md](ARCHITECTURE.md), [DATA_MODEL.md](DATA_MODEL.md),
[COVENANT_DSL.md](COVENANT_DSL.md), and [THREAT_MODEL.md](THREAT_MODEL.md).

---

## Non-negotiable rules

- Production code never reads `ground_truth.json`; it is calibration-only.
- Ledger signs are preserved at ingestion. Positive covenant magnitudes are created only by a
  fact or binding rule that defines the sign semantics.
- Monetary and scoring decisions use `Decimal`, including final JSON serialization.
- Filenames are opaque. Documents and dataset files are discovered from content and schema.
- LLM output is a proposal, never an authoritative fact, calculation, status, evidence ID, or
  executable program.
- Missing information is not zero. Ambiguity is not resolved by selecting the first candidate.
- Every accepted input, adjustment, exclusion, and result retains source provenance.
- A recoverable document, scenario, or covenant failure must not terminate unrelated cases.
- No recoverable failure may disappear into a log line: it must be present in `warnings.json`.
- Programmer errors and broken invariants are not silently converted into business warnings.

---

## Definition of a successful private run

Success has separate levels and the run report must not conflate them:

1. **Operational completeness** — all discoverable inputs, scenarios, and template cells were
   visited, even if some produced warnings.
2. **Semantic completeness** — every material covenant span was represented, marked
   non-computational, or explicitly classified as ambiguous/unsupported.
3. **Binding completeness** — every expression input is `BOUND`, `MISSING`, `AMBIGUOUS`,
   `CONFLICTED`, or `UNSUPPORTED`; no input silently disappears.
4. **Calculation readiness** — types, currencies, periods, entity scopes, authorities, and input
   bindings passed validation.
5. **Release readiness** — every submitted cell is calculated and independently verified, or an
   explicit competition-mode override was requested.

No architecture can guarantee the correct answer when the private data omits a necessary fact or
contains an inherently qualitative covenant. The system must guarantee that such a condition is
visible, isolated, and does not corrupt other cells.

---

## Target architecture

```text
documents + ledger + template
    ↓
canonical source snapshot
    ↓
document relations and claim-level authority
    ↓
validated typed fact snapshot       covenant clause sources
    ↓                                   ↓
fact queries                    semantic specifications
    └───────────────────┬──────────┘
                        ↓
                  explicit input binder
                        ↓
             validated bound execution plans
                        ↓
                deterministic Decimal runtime
                        ↓
       counterfactual evidence + independent verification
                        ↓
       candidate submission + warnings + release decision
```

The compiler describes the covenant. The fact layer describes what the sources prove. The binder
connects the two. The evaluator only executes a fully bound plan.

---

## Extensibility for unseen covenants

### Primitive facts versus clause-local definitions

Use a versioned registry for primitive concepts such as revenue, cash, interest-bearing debt,
operating expense, and interest expense. Each concept declares:

- value type: money, ratio, percentage, count, Boolean, or date;
- temporal type: instant or duration;
- sign semantics and permitted aggregation;
- currency and required dimensions;
- valid entity and consolidation scopes.

Do not add a global enum member for every covenant-defined measure. The agreement may define new
local measures by composing primitive facts:

```text
Net Debt = Gross Debt - Unrestricted Cash
Adjusted EBITDA = Revenue - Operating Expenses + Permitted Addbacks
Leverage = Net Debt / Adjusted EBITDA
```

The existing `Metric` enum remains only as a temporary compatibility adapter while the public
baseline is migrated.

### Covenant specification and closed runtime

Clause processing is split into:

```text
segmentation
→ semantic specification
→ definition graph
→ source-span coverage
→ typed expression
→ deterministic validation
```

The runtime accepts only bounded operations such as `Input`, `Literal`, `Add`, `Subtract`,
`Multiply`, `Divide`, `Min`, `Max`, `Absolute`, `Sum`, and a restricted `Conditional`. It rejects
unknown operations, cycles, excessive depth, incompatible units, stock/flow mistakes, implicit FX,
and inconsistent periods before calculation.

An unseen formula over available primitive facts therefore requires no evaluator change. A truly
new primitive concept becomes a validated proposal and cannot be used until its source and type are
established.

### Explicit input binding

Every expression input becomes a typed `FactQuery`. Binding produces one of:

```text
BOUND | MISSING | AMBIGUOUS | CONFLICTED | UNSUPPORTED
```

A `BOUND` result freezes included and excluded fact IDs, reasons, aggregation, conversion facts,
authority decisions, and the source-snapshot hash. The evaluator never reads documents, searches
transaction descriptions, invokes a model, or adds facts after binding.

An empty binding is a verified zero only when the candidate universe is complete and every
candidate has an explicit disposition. Otherwise it is missing or ambiguous.

### Material-impact analysis

Unresolved ledger rows are evaluated relative to demanded facts, rather than merely counted. For
each unresolved candidate, calculate its possible contribution interval and propagate intervals
through the expression:

- if all possible values produce the same status, the status is stable;
- if the `actual` interval is acceptably narrow, record the estimate and uncertainty;
- if the interval crosses the threshold or the scoring tolerance, require semantic fallback or
  review;
- never replace an unresolved interval with zero.

This directs expensive semantic analysis to rows that can affect the answer and avoids requiring
classification of irrelevant ledger noise.

---

## LLM boundary and fallback ladder

Models may propose only:

- document metadata and relationships with exact source spans;
- typed authority claims;
- covenant semantic specifications and definition graphs;
- candidate bindings between existing facts and specification inputs.

Every proposal is validated against source hashes, spans, numeric anchors, the concept registry,
allowed expression nodes, type rules, account/period scope, and authority policy.

Per cell, use this fallback ladder:

1. Deterministic clause interpretation and exact fact rules.
2. Validated model proposal for an unsupported or ambiguous clause.
3. Validated semantic binding proposals for material unresolved fact candidates.
4. Independent second proposal or replay check when a decision remains material.
5. Interval analysis and deterministic execution.
6. Explicit `REVIEW_REQUIRED` or `UNRESOLVED` if no validated plan exists.

The fallback may add a valid plan, but it may not overwrite a validated deterministic result without
an explicit disagreement finding.

---

## Failure isolation and warnings output

### Failure scopes

Recoverable failures are caught at the narrowest safe boundary:

| Scope | Example | Behaviour |
|---|---|---|
| Page/document | OCR timeout, corrupt decoy PDF | Record warning; continue other pages/documents |
| Authority claim | conflicting or expired claim | Mark claim conflicted; continue unrelated claims |
| Scenario | account cannot be mapped | Mark its cells unresolved; continue other scenarios |
| Covenant cell | unsupported definition, missing fact, zero denominator | Record cell result and warning; continue remaining cells |
| Model call | timeout, refusal, malformed proposal, exhausted budget | Reject proposal; continue fallback ladder |
| Global/fatal | no unique ledger/template, invalid template, output cannot be written | Record fatal issue where possible; stop because safe continuation is impossible |

Only expected domain exceptions are isolated. Unexpected exceptions, assertion failures, invalid
internal states, and hash mismatches are recorded as fatal rather than being hidden as unresolved
business cases.

### Internal cell states

Every template cell receives one internal state:

```text
CALCULATED | REVIEW_REQUIRED | UNRESOLVED | ERROR
```

`status`, `actual`, and evidence are optional internally until a cell is calculated. Submission
serialization is a separate policy boundary and cannot reinterpret missing values as valid zeros.

### `warnings.json`

Every run writes a separate, deterministic, machine-readable `warnings.json`, including when it is
empty. It contains no chain-of-thought or secrets.

```json
{
  "schema_version": "1",
  "run_id": "content-derived-id",
  "summary": {
    "warnings": 1,
    "errors": 0,
    "affected_scenarios": 1,
    "affected_cells": 1,
    "release_ready": false
  },
  "issues": [
    {
      "severity": "WARNING",
      "stage": "binding",
      "code": "MISSING_REQUIRED_FACT",
      "scenario_id": "...",
      "account_id": "...",
      "clause_id": "6.2",
      "message": "Required fact could not be bound.",
      "source_refs": [],
      "recoverable": true,
      "fallback_used": "none",
      "recommended_action": "Review the covenant definition and source documents."
    }
  ]
}
```

Requirements:

- stable warning codes, schema version, and deterministic ordering;
- scenario, account, clause, stage, source references, fallback, and recommended action when known;
- deduplication by stable issue identity without dropping repeated source evidence;
- atomic write before the final process exit;
- summary counts reconciled against calculation and run reports;
- redaction of API keys, prompts containing unrelated private text, and filesystem secrets.

### Output and exit policy

The run produces these artifacts independently:

- `calculation-report.json` with every internal cell state;
- `warnings.json` with all recoverable and fatal issues;
- `candidate-submission.json`, template-complete when a configured last-resort candidate policy can
  fill every cell;
- `submission.json` only when release gates pass, unless the operator explicitly requests
  `--allow-unresolved-candidate`;
- `run-report.json` with hashes, counts, readiness, and exit reason.

An explicit competition-candidate override may publish a non-ready candidate, but each affected
cell must have a warning stating the fallback and assumptions. There is no silent
`COMPLIANT`/`0` default.

Exit codes:

- `0`: processing complete and release-ready;
- `2`: processing complete, reports/candidate written, but one or more cells require review;
- `1`: global fatal failure prevented safe completion.

---

## Revised implementation roadmap

### P0 — Freeze baseline and select one production path

**Status: complete (2026-08-09).** The CLI and production-facing tests import the single
`covenant_agent.pipeline` orchestrator. The competing legacy orchestrator has been removed. Legacy
rule/Engine A/B modules remain temporarily as test-supported compatibility code while their useful
coverage is migrated in later phases; they are not reachable from the CLI calculation path.

- Preserve current public outputs, audits, and mutation results as regression fixtures.
- Make `run.py` and tests exercise one production orchestrator.
- Move useful tests off the legacy `engine_a.py` stack before removing it.
- Decouple calculation tests from optional OCR/model imports.
- Add exact Decimal JSON serialization.

Acceptance: the production path reproduces 36/36; pure unit tests run without OCR or model
services; no second calculation model is reachable from the CLI.

Verified result: exact Decimal submission rendering rejects binary floats and missing template
cells; optional OCR/model/PDF packages load only at their capability boundaries; the legacy
dataframe verifier was replaced with an independent pure-Decimal implementation; 256 tests pass
and 27 environment/slow tests skip cleanly on a host without the document/model dependencies.

### P1 — Canonical sources and provenance

**Status: complete (2026-08-09).** The CLI now constructs a frozen, content-addressed source
snapshot before calculation and passes its validated ledger observations into the production
orchestrator. Document aliases are grouped by content rather than filename; native-text and OCR
adapters retain page boundaries, extraction methods, stable span IDs, and native PDF bounding
boxes. Ledger parsing retains the original signed `Decimal`, raw amount spelling, physical row,
row hash, and structured issues for rows that cannot be validated.

- Add immutable document/page/span and ledger-observation models.
- Build a content-derived source snapshot and internal document manifest.
- Retain hashes, bounding boxes, extraction method, and original signed ledger values.

Acceptance: every canonical document span and ledger observation has a stable, content-bound
reference suitable for later claims/facts; renaming or reordering inputs does not change semantics.

Verified result: byte-level and semantic snapshot identities are separate, so source bytes remain
fully auditable while PDF renames, CSV row reversal, JSON key reordering, and equivalent Decimal
spellings leave semantic identity unchanged. Provenance reference types are available for the P2
fact adapters and P3 claim layer; legacy calculation records continue to carry their document hash
until that migration. On the public corpus the snapshot records 200 content-unique documents,
1,473 ledger observations, and zero ledger-ingestion issues. The full suite passes with 272 tests
and 27 environment/slow skips; the checked-in submission remains 36/36.

### P2 — Typed facts and concept registry

**Status: complete (2026-08-09).** Added a frozen, versioned primitive concept registry; closed
typed values for money, ratios, percentages, counts, Booleans, dates, and text; explicit temporal,
sign, aggregation, dimension, entity-scope, validation, and presence semantics; and immutable
document adjustment events. The public-baseline extractors now pass through a provenance-preserving
compatibility adapter before the calculation engine. `Metric` remains only the planned temporary
adapter used by that engine.

- Add typed values, temporal types, dimensions, subjects, provenance, and validation state.
- Convert existing metrics and document adjustments through compatibility adapters.
- Represent adjustments as immutable events rather than row mutation.

Acceptance: a new registry concept does not require evaluator changes; every converted fact points
to a canonical source reference; missing and verified zero are observably different; binary floats
cannot cross a calculation boundary.

Verified result: registry extension is data-only; `MISSING`, `OBSERVED`, and `VERIFIED_ZERO` are
separate validated states; exact numeric models reject float inputs and non-finite values; ledger
facts point to canonical ledger rows; document facts and adjustment events point to OCR/native
source spans; and compatibility round-trip tests reproduce the same metric totals.

### P3 — Claim-level authority

**Status: complete (2026-08-09).** Added source-bound authority claims, typed document relations,
versioned per-predicate authority tiers, deterministic claim decisions, and claim-resolution
snapshots. Fact candidates are extracted from all account-linked relevant documents rather than
only a single document selected for an entire purpose. The engine receives only assertions accepted
by claim-level resolution; every rejected or conflicted decision remains in diagnostics with its
source references.

- Extract source-bound claims and typed document relations.
- Apply versioned authority policies by claim, account/entity, and period.
- Preserve conflicts instead of selecting a whole document as universally authoritative.

Acceptance: every claim points to a canonical document span or ledger row; stale, foreign-scope,
unsupported, or conflicting claims cannot enter a validated fact snapshot; unrelated valid claims
from the same documents remain usable.

Verified result: tests cover equal-authority value conflicts, equivalent-claim merging, current vs
superseded sources, foreign account scope, reporting-period scope, multi-document ambiguity,
unrelated-claim isolation, and the reference-gated precedence of a final AUP report over audited
notes. Production-path coverage confirms candidate document claims are converted, resolved, and
admitted as typed facts or immutable events. The full suite passes with 305 tests and 27
environment/slow skips; the checked-in submission
continues to score 36/36.

### P4 — Semantic covenant specification

**Status: complete (2026-08-09).** Covenant clauses now compile into a source-bound,
content-addressed specification with clause coverage, local definition graphs, a closed expression
vocabulary, exact numeric anchors, static concept/scope/period/unit validation, and bounded graph
depth. The optional model fallback proposes this same generic contract and cannot introduce an
unregistered primitive, unanchored threshold/literal, unknown operation, or executable code.

- Separate segmentation, specification, definition graph, coverage, and expression generation.
- Retain the current compositional parser as the deterministic first pass.
- Add validated model proposals for unseen wording and compositions.

Acceptance: every material clause span has a disposition; unseen synthetic formulas over known
facts compile without code changes; unanchored thresholds and invented concepts are rejected.

### P5 — Input binder and completeness

**Status: complete (2026-08-09).** Every demanded input becomes a content-addressed `FactQuery`
and immutable binding snapshot. Bindings freeze accepted/rejected assertion IDs, authority
decisions, row-by-row dispositions, provenance, exact values or uncertainty intervals, and one of
the five explicit binding states. The legacy metric rollup is confined to a compatibility adapter
inside the binder and is no longer reachable from the evaluator.

- Implement fact queries and explicit binding states.
- Store inclusions, exclusions, authority decisions, and snapshot hashes.
- Add per-query row dispositions and material-impact intervals.

Acceptance: the evaluator has no document, classifier, or model imports; every expression input is
bound or explicitly unresolved; omitted candidate facts are detected.

### P6 — Typed deterministic runtime

**Status: complete (2026-08-09).** A pure Decimal interpreter executes only validated bound plans
and supports the complete closed expression vocabulary, local definitions, applicability,
rounding/materiality policy, and content-addressed traces. It imports no document, classifier, or
model modules and returns typed issues for unresolved inputs, zero denominators, unit violations,
and invalid graphs.

- Implement the closed AST, type checker, Decimal evaluator, applicability, rounding, and trace.
- Make calculation a pure function of a validated plan and fact snapshot.

Acceptance: identical plan and snapshot produce byte-identical reports; invalid units, periods,
currencies, cycles, and zero denominators produce typed cell issues without terminating other
cells.

### P7 — Evidence and independent verification

**Status: complete (2026-08-09).** Evidence is selected only for a unique counterfactual flip (or
a unique authority-corrected flip); aggregate ambiguity returns `null`. A separate interpreter
reconstructs identities, accepted assertions, candidate contributions, arithmetic, rounding,
applicability, and status without calling the primary evaluator. Exact binding intervals and
status-stability gates are required for release.

- Retain unique counterfactual evidence selection; never fall back to largest contributor.
- Independently reconstruct bindings and arithmetic from fact provenance.
- Add status-stability and actual-uncertainty release gates.

Acceptance: aggregate/non-unique evidence is `null`; mutations to binding, FX, scope, period, or
adjustments are caught by verification.

### P8 — Failure-isolated orchestration and artifact publication

**Status: complete (2026-08-09).** The single orchestrator visits all template cells, isolates
recoverable document/scenario/clause/binding/calculation/model failures, and records stable typed
issues. The CLI atomically publishes a candidate, calculation report, warnings report, run report,
and (only after release gates, unless explicitly overridden) the submission. Content-derived IDs,
OCR/model caches, bounded OCR/model execution, telemetry, redaction, and exit codes 0/2/1 make runs
replayable and operationally visible.

- Introduce stage/scenario/cell result boundaries and typed domain exceptions.
- Implement `warnings.json`, calculation report, candidate output, run report, exit codes, and
  atomic writes.
- Add resumable content-hashed stages and bounded model/cache telemetry.

Acceptance: an intentionally corrupt document, unsupported covenant, missing fact, and model
timeout in separate scenarios produce warnings while unaffected scenarios complete; summaries and
exit status match the reports.

### P9 — Private generalization and clean-room rehearsal

**Status: complete (2026-08-09).** Always-on suites cover every runtime operation, clause-local
synthetic formulas, generic model proposals, missing-versus-zero, zero denominators, binding
mutation detection, corrupt-document and sibling-cell isolation, warning redaction and
determinism, source mutations, prompt-injection-shaped prose, and production-literal scans. A
fresh model-disabled public-corpus run visited, calculated, and independently verified all 36
cells and scored 36/36. A consecutive replay produced byte-identical submission, candidate,
calculation, warning, run, and per-scenario audit artifacts. The full suite passes with 372 tests
and 11 environment/slow skips.

- Add leave-one-family-out, generated-expression, paraphrase, conflict, and missing-data suites.
- Run without public truth or public fixtures mounted.
- Compare deterministic fast and validated heavy runs at specification, binding, actual, status,
  and evidence level.

Acceptance: all template cells are visited; every unresolved result is visible; no public scenario
literal exists in production; release artifacts are schema-exact and content-hash reproducible.

---

## Testing strategy for unseen data

- **Grammar-generated formulas:** generate valid expressions not present in production source and
  verify that the evaluator requires no modification.
- **Leave-one-family-out:** disable each known formula family and require the semantic fallback to
  recover it through the general specification contract.
- **Paraphrase and multilingual:** change wording, order, inflection, and OCR confusables while
  preserving meaning.
- **New local definitions:** introduce Net Debt, Adjusted EBITDA, Eligible Liquidity, and other
  clause-local definitions over registered primitives.
- **Missing versus zero:** verify that absent facts never become zero without a completeness proof.
- **Stock versus flow:** reject summing period-end cash/debt observations as annual flows.
- **Currency:** require explicit conversion facts and test missing/conflicting rates.
- **Authority:** test supersession, partial authority, conflicting claims, and foreign periods.
- **Ledger mutations:** split/merge rows, reorder data, rename IDs, inject distractors, and create
  summary/underlying double-count risks.
- **Material ambiguity:** place unresolved candidates below, near, and across the covenant boundary.
- **Failure isolation:** inject independent OCR, document, clause, binding, and model failures and
  assert that all unaffected cells still calculate.
- **Warning contract:** validate schema, ordering, deduplication, source references, summary counts,
  redaction, atomicity, and deterministic bytes.
- **Anti-leakage:** production runs with ground truth physically absent and contains no public
  answer/identifier rules.

The public score remains a final regression check only; it must never select formulas, facts,
bindings, fallbacks, or warning policy.

---

## Definition of Done

- One production orchestrator processes every discovered scenario and template cell.
- A new covenant composition over available primitive facts can compile and execute without
  evaluator or classifier code changes.
- Every input is explicitly bound or has a typed unresolved state; missing facts never become zero.
- Calculation consumes only validated bound plans and fact snapshots.
- Every result and exclusion is reproducible from source provenance.
- Recoverable failures are isolated to their document, scenario, claim, or cell.
- `warnings.json` is always written, deterministic, schema-valid, and reconciled with run results.
- Unaffected cases complete when another case is unsupported, corrupt, ambiguous, or missing data.
- `candidate-submission.json` is produced where configured; promotion to `submission.json` follows
  an explicit release policy with no silent placeholder answers.
- Evidence is uniquely counterfactually decisive or `null`.
- Public regression remains 36/36, unseen-data tests pass, and production remains independent of
  ground truth.
