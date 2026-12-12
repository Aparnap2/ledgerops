# LedgerOps Validation Rules (VAL-001…VAL-010)

_Purpose: exactly what the deterministic rules check, with tolerances and
evidence fields — the arithmetic truth layer that sits between extraction
and human approval. Sources: `backend/validation/rules/*.py`,
`backend/validation/registry.py`, `backend/validation/engine.py`,
`backend/validation/duplicates/scoring.py`. Rules are pure functions of
(extraction, context, config); the engine imports no LLM/provider code._

## Engine contract

- `ValidationContext` carries: plain `extraction`, optional `evidenced`
  extraction, `document_type`, `received_at`, `period_start/end`,
  `supplier_master`, `duplicate_candidates`, supporting-document flags,
  and `ValidationConfig` (`amount_tolerance = 0.01`,
  `tax_rate_tolerance = 0.01`, `gstin_checksum = True` by default).
- Output `ValidationResult{passed, issues[], ruleset_version}`; issues are
  sorted by `(code, field or "", message)` so output depends only on input
  + ruleset version, never on registration order (byte-identical
  `model_dump_json()` for same input+version — `engine.py`).
- Each `ValidationIssue` is `{code, severity, field, message, evidence}`
  (`contracts/extraction/models.py`); severity ∈
  `LOW/MEDIUM/HIGH/CRITICAL`.
- **Runner wiring (`backend/application/services/exceptions.py:run_validation`):**
  period bounds come from the document's accounting period and duplicate
  candidates are computed live, but `supplier_master=None` and
  `has_supporting_document=False, require_supporting_document=False` are
  hard-coded — so **VAL-005 and VAL-010 are implemented and unit-tested
  but cannot fire in the production pipeline yet** (no supplier registry /
  supporting-document requirement exists). Do not claim otherwise.
- Any issue → `validation_runs.result = FAILED`, one `exceptions` row per
  issue (idempotent per document+code+extraction), document parks in
  `REVIEW_REQUIRED`. Severity consequences: `HIGH`/`CRITICAL` block
  approval (see [STATE_MACHINES.md](STATE_MACHINES.md)); `CRITICAL` cannot
  be dismissed. No rule emits `CRITICAL` today (max is `HIGH`).

## The ten rules (all version 1, `rules/v1`)

| ID | Inputs checked | Condition (issue emitted when…) | Severity / field | Evidence (`expected` / `extracted` / `difference`) |
|---|---|---|---|---|
| VAL-001 Required fields (`rules/required.py`) | `supplier_name`, `invoice_number` (non-blank), `invoice_date`, `grand_total` | any is absent/blank — one issue per missing field | `HIGH` / the missing field | `{}` (empty) |
| VAL-002 Date validity (`rules/dates.py`) | `invoice_date` vs `received_at`; `due_date` vs `invoice_date` | invoice date after received date; or due date before invoice date. Absent dates skipped (VAL-001 owns them) | `HIGH` / `invoice_date`, `due_date` | ISO dates: expected = bound, extracted = actual |
| VAL-003 Period plausibility (`rules/dates.py`) | `invoice_date` ∈ [`period_start`, `period_end`] (inclusive) | outside period; runs only when period + date present | `MEDIUM` / `invoice_date` | expected `"start..end"`, extracted date |
| VAL-004 GSTIN (`rules/gstin.py`) | `supplier_gstin`, `buyer_gstin` when present | fails regex `[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]` or mod-36 checksum (skipped when `config.gstin_checksum=False`) | `HIGH` / the GSTIN field | `extracted` = value; `expected` = `"valid GSTIN format/checksum"` |
| VAL-005 Supplier match (`rules/supplier.py`) | extracted vs `supplier_master` name/GSTIN | either present-on-both-sides value differs (name: casefold + whitespace-collapsed). **Unwired in runner** (master always None) | `MEDIUM` / `supplier_gstin`, `supplier_name` | expected = master value, extracted = document value |
| VAL-006 Line totals (`rules/arithmetic.py`) | per line `quantity × unit_price` vs `total_amount`; Σ line totals vs `taxable_value` | `|expected − extracted| > amount_tolerance` (exactly tolerance passes) | `HIGH` / `lines[i].total_amount`, `taxable_value` | stringified Decimals: computed / stated / abs gap. Lines missing qty/price/total are skipped for the per-line check |
| VAL-007 Tax reconciliation (`rules/arithmetic.py`) | per line `taxable_value × tax_rate/100` vs `tax_amount`; Σ line tax vs `cgst+sgst+igst` (missing = 0) | `|diff| > amount_tolerance`; invoice-level check only when a line tax and ≥1 component present | `HIGH` / `lines[i].tax_amount`, `tax_total` | as VAL-006 |
| VAL-008 Grand total (`rules/arithmetic.py`) | `taxable_value + cgst + sgst + igst` vs `grand_total` | `|diff| > amount_tolerance`; skipped when grand total or taxable missing; currency-mismatch branch exists but is unreachable while `Money.currency` is `Literal["INR"]` | `HIGH` / `grand_total` | as VAL-006 (or the two currencies in the mismatch branch) |
| VAL-009 Duplicate candidate (`rules/duplicate.py`) | `duplicate_candidates` on the context (computed by `duplicates/scoring.py`) | one `MEDIUM` issue **per candidate** — surfacing only, never rejects/deletes | `MEDIUM` / `field=None` | candidate dict passed through: `{document_id, score (string), matched_fields}` |
| VAL-010 Supporting document (`rules/supporting.py`) | `require_supporting_document ∧ ¬has_supporting_document` | required-but-missing → single issue. **Unwired in runner** (both flags False) | `MEDIUM` / `field=None` | `{}` |

All arithmetic is `Decimal`; comparisons are strictly-greater-than
tolerance, and evidence carries stringified Decimals — never a fraud claim,
just expected-vs-extracted-vs-difference for a human.

## Duplicate scoring feeding VAL-009 (`backend/validation/duplicates/scoring.py`)

Highest single tier only (not cumulative); missing values never match;
self excluded; different-client documents excluded **except** identical
content hash; threshold `0.700`; deterministic order `(-score, document_id)`.

| Score | Tier |
|---|---|
| 1.000 | identical `sha256` (case-insensitive) |
| 0.950 | same client + supplier GSTIN + invoice number |
| 0.900 | same client + invoice number + invoice date |
| 0.800 | same client + invoice number |
| 0.700 | same client + grand total + invoice date + normalized supplier name |

## Ruleset versioning policy

- Current ruleset: `RULESET_VERSION = "rules/v1"`
  (`backend/validation/registry.py`), stamped on every
  `validation_runs.rule_set_version` and inside `results` JSONB.
- **A stored run's ruleset version never changes meaning.** Changing a
  rule's semantics = new rule version and/or new `rules/v1`-style ruleset
  id, with the old version retained for replay
  ([DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md) §6/§10).
  Registry keys rules by `(id, version)` and rejects duplicate
  registration; ordering is always `(id, version)`.
- Tolerance/config changes are semantic changes: they change verdicts for
  the same extraction, so they belong to a new ruleset version, not a
  silent config edit. (No config-plumbing endpoint exists at `5e740ea`;
  defaults in `ValidationConfig` are the operative values.)
- Known contract limits (explicit, not hidden): currency is literal `INR`;
  tax is modelled as exclusive CGST/SGST/IGST components summing with the
  taxable value. Inclusive tax, discounts/charges lines, partial payments
  and multi-currency are **not modelled** — they must arrive as contract +
  rule changes with their own VAL coverage.
