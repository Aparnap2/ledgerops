# Document Intelligence Evaluation Framework (DIEF)

DIEF evaluates the document transformation chain
**Source → Parsing → OCR → Layout → Normalization → Extraction →
Validation → Human intervention** stage by stage. For every corpus case and
every stage it records what went in and out (hashes), which exact
transformation ran (versioned), how long it took, what it produced
(stage-specific metrics), and — when a stage failed — a failure class mapped
from the existing provider error taxonomy. It is an offline measurement
harness: it only *reads* through the existing OCR adapters, extractors, and
validation rules, and it changes no production processing behaviour,
defaults, or routes.

## Current evidence limits (read this first)

- **The representative real-document corpus does not exist yet.** The only
  corpus DIEF ships with is the deterministic synthetic generator in
  `evals/dief/synthetic.py`. Every synthetic sample is labelled
  `source_kind="synthetic-rendered"`, every report carries
  `corpus_has_real_documents` (any `real-*` case?), and synthetic runs are
  **plumbing evidence only**: they prove the harness measures each stage and
  records failures honestly. They are **not** invoice-accuracy evidence, and
  no accuracy number from them may be quoted as real-world performance.
- The older `evals/datasets/gold-v1.json` placeholders are invalid documents
  (their "PDF" contents are tiny placeholders) and must not be used as DIEF
  gold either; DIEF gold is its own manifest format (below).
- Accuracy is therefore **unproven** until a real corpus exists. DIEF's
  value today is the measurement instrument plus the adoption gates below,
  not any headline metric.

## Stage table

Each transformation is measured the same way (the founder's list):

| Stage | Input → Output evidence | Transformation version recorded | Metrics recorded |
| --- | --- | --- | --- |
| Source / ingest | file SHA-256 (verified against manifest) → same digest, size, sniffed MIME | `dief-ingest/v1 (magic-byte sniff)` | `size_bytes`, `mime_type`, `sha256_verified` |
| Parsing (per parser) | source SHA-256 → parser `output_sha256` (or DIEF canonical digest) | parser name + version + backend (e.g. `tesseract/<--version> (backend=tesseract-binary, lang=eng, psm=6, dpi=200)`, `liteparse/<dist version> (backend=tesseract)`) | page count, output-digest provenance |
| OCR (per parser) | parsed output → same digest (the adapters parse+OCR in one call; both records share one execution and its latency, never double-counted) | same parser label | page count, char count, item count, items with bbox/confidence, language |
| Layout (per parser) | OCR digest → digest of `(page, item, coordinates)` payload | parser label | pages, `item_count`, `items_with_bbox` |
| Normalization (per parser) | layout digest → digest of whitespace-normalized page texts | `whitespace-casefold/v1` | page count, normalized char count |
| Evidence preservation (per parser) | normalization digest → digest of per-item containment results | `evidence-containment/v1 (whitespace+casefold)` | per gold item: `page_match` (normalized `source_text` in the cited page), `found_anywhere` (in any page); pooled `page_match_rate` / `found_anywhere_rate` |
| Extraction | source SHA-256 → digest of the evidenced extraction JSON (provider consumes source bytes; OCR-based providers OCR internally) | extractor name + model (stub: `stub/stub-fixture-v1`; OpenRouter: `openrouter/<model>`) | availability, document type, confidence, cost (when reported), critical-field exact matches vs gold (money compared Decimal-normalized), per-field verdicts |
| Validation | source SHA-256 → digest of the validation result JSON | ruleset version (e.g. `rules/v1`) | `issues_count`, `passed`, issue codes |
| Human intervention | validation/extraction digest → digest of the derived verdict | `dief-human-intervention/v1 (derived)` | `required`, `reasons` (derived, never executed) |

Every stage record carries: `stage`, `status`
(`ok`/`error`/`skipped`/`unavailable`), `input_sha256`, `output_sha256`,
`transformation_version`, `latency_ms`, `error_class`
(`null` | `config` | `output` | `transient` | `unknown`), `error`, and a
stage-specific `metrics` dict. Error classes map from the provider taxonomy:
`ProviderConfigError → config`, `ProviderOutputError → output`,
`ProviderUnavailable`/`ProviderRateLimited → transient`, anything else →
`unknown`. Skipped stages record a `metrics.reason` and never an error
class, so "did not run" is never conflated with "ran and failed".

Human intervention is **required** when any of: extraction is unavailable,
any critical field mismatches gold, validation reports issues, validation
fails to run, or any requested parser errors. The aggregate
`intervention_rate` is the fraction of cases requiring it.

Extraction scoring: for each field in (gold critical fields ∪ predicted
present fields, excluding the always-present `currency` default), a correct
prediction is TP; a present-but-wrong (or gold-less) prediction is FP; a
gold field that is missing or wrong is FN. Precision/recall/F1 are derived
from those counts and are `null` when a denominator is zero (e.g. no
extraction was requested at all) — never fabricated zeros.

### Document-level outcomes (`aggregates.document_outcomes`)

Alongside the per-stage and per-field aggregates, every report carries a
`document_outcomes` block summarising whole-document results:

| Key | Meaning |
| --- | --- |
| `cases_total` | Corpus cases in the run |
| `all_critical_correct_pct` | Fraction of cases where extraction was available **and** every `gold.critical` field matched exactly (money-like values compared Decimal-normalized) |
| `requiring_human_correction_pct` | The existing intervention rate, also kept as `intervention_rate` for backward compatibility |
| `blocked_by_validation_pct` | Fraction of cases where the validation stage ran and did not pass |
| `simulated_approved_pct` | Fraction simulated-approved: extraction available, validation passed (no validation issues), and all critical fields correct |
| `simulated_approved_and_exported_pct` | Same simulated-approved set — export is deterministic from the approved snapshot, so no separate export step exists to measure |
| `median_processing_seconds` / `p95_processing_seconds` | Nearest-rank median / p95 (`ceil(0.95·n)`) of per-case processing time: the sum of executed stages' `latency_ms` ÷ 1000 (the `parse:<parser>`/`ocr:<parser>` pair shares one adapter execution and is counted once) |
| `cost_per_approved_document_usd` | Total reported extraction cost (Decimal sum of `cost_usd` over every case that reported one) ÷ simulated-approved count, as a string; `null` when the approved count is zero or no case reported cost |
| `critical_field_exact_match` | Per-field exact-match fraction over cases with an extraction and gold for that field |

Despite the `_pct` suffix, **all of these are fractions in `[0, 1]`**, consistent
with `intervention_rate` semantics. Denominators are `cases_total` for every
fraction except `critical_field_exact_match` (per-field eligible cases).
When extraction is unavailable for every case, `all_critical_correct_pct` and
both simulated fractions are `0.0` (not `null`), cost is `null`, and per-field
rates are `null`; percentile fields are `null` only for an empty sample. The
`simulated_*` keys are **simulated**: DIEF is an offline harness and executes
no approval or export — it only predicts, from the recorded extraction and
validation stages, which documents would have been approved.

## Corpus format

A corpus is a directory with `manifest.json` and the files it pins:

```json
{
  "version": 1,
  "generation_log": ["optional, written by the synthetic generator"],
  "cases": [
    {
      "id": "case-1",
      "file": "case-1.pdf",
      "sha256": "<64 lowercase hex of the file bytes>",
      "source_kind": "synthetic-rendered | real-scan | real-born-digital",
      "gold": {
        "document_type": "PURCHASE_INVOICE | null",
        "critical": {"invoice_number": "INV-1001", "grand_total": "118.00"},
        "evidence": [
          {"field": "invoice_number", "page": 1, "source_text": "Invoice INV-1001"}
        ]
      }
    }
  ]
}
```

The loader (`evals/dief/corpus.py`) is strict and raises `CorpusError`
(CLI exit 2) on: duplicate ids, sha256 mismatch with the file bytes,
unknown `source_kind`, non-string critical values, malformed gold/evidence
records, missing files, or files escaping the corpus directory.

### Adding real documents later

The representative corpus is built by adding cases, not by changing code:

1. Collect real documents (scans → `real-scan`, born-digital files →
   `real-born-digital`) with permission to store them; never commit real
   invoices to this repo by default — keep the corpus in an access-controlled
   location and point `--corpus` at it.
2. For each document, write gold by hand from the document itself:
   `critical` values are the exact field values (money as decimal strings,
   e.g. `"118.00"`), and each `evidence.source_text` is copied verbatim from
   the rendered page it cites (that is what the containment check measures).
3. Compute each file's SHA-256 into the manifest (the loader rejects any
   mismatch, so stale gold cannot silently pass).
4. Run DIEF; reports will show `corpus_has_real_documents: true`, which is
   the precondition for quoting any accuracy number at all.

### Corpus intake requirements

Real cases enter a corpus only through permissioned intake, recorded per
case in the manifest's optional `provenance` object (string metadata passed
through by the loader; written by `scripts/intake_corpus.py`):

- `source` — the source organisation the document came from;
- `permission_basis` — why LedgerOps is permitted to store and evaluate on
  this document (e.g. customer consent, contract, internal test tenant);
- `redaction_status` — PII/redaction state of the stored bytes (e.g.
  `redacted`, `synthetic-fake-data`, `not-assessed`); unredacted real PII is
  never committed to this repository;
- scanned vs born-digital, captured immutably by `source_kind`
  (`real-scan` vs `real-born-digital`), plus the SHA-256 of the bytes at
  intake, which the loader verifies on every run.

Intake rules:

- Use `scripts/intake_corpus.py` (below) rather than editing manifests by
  hand: it refuses an existing case id, refuses a destination file whose
  bytes differ, and validates the corpus with the loader before the intake
  stands (rolling back otherwise).
- The corpus must meet diversity targets before any threshold verdict is
  quoted: enough distinct vendors/suppliers and document types/layouts that
  no single vendor or layout dominates, both `real-scan` and
  `real-born-digital` represented where production sees both, and
  multi-page cases included. A corpus that is one vendor's template in many
  copies is plumbing evidence however it is labelled.
- **`synthetic-rendered` vs `real-*` is immutable.** A synthetic-rendered
  case is generated plumbing (the synthetic generator's own rendering of its
  own gold) and may never be relabelled `real-*`; a real document may never
  be downgraded to `synthetic-rendered` to make a run look clean. Reports
  carry `corpus_has_real_documents` precisely so the distinction survives
  into every quoted number.

```bash
uv run python -m scripts.intake_corpus \
  --corpus /path/to/corpus --file /path/to/invoice.pdf --id real-0001 \
  --source-kind real-scan --gold /path/to/real-0001.gold.json \
  --source "Example Accounting Ltd" \
  --permission-basis "customer consent 2026-11, contract §4" \
  --redaction-status redacted
```

## How to run

```bash
# 1. Generate the synthetic plumbing corpus (deterministic)
uv run python -m evals.dief.synthetic --output /tmp/opencode/dief-corpus

# 2. Evaluate it stage by stage (report JSON also goes to stdout)
uv run python -m evals.dief.run \
  --corpus /tmp/opencode/dief-corpus \
  --parsers tesseract,liteparse \
  --extractor none \
  --output /tmp/opencode/dief-report.json

# 3. Unit tests
uv run pytest tests/unit/test_dief.py -q
```

Runner options:

- `--parsers tesseract[,liteparse]` — which existing adapters to run
  (tesseract always; liteparse is the opt-in spike adapter, backend
  `tesseract`). A parser that is not installed/binary-missing records a
  per-case `config` error and the report is still produced.
- `--extractor none|stub|openrouter` — `none` records extraction as skipped
  ("not requested"); `stub` uses the fixture-backed stub extractor
  (fixtures keyed by content SHA-256; a miss is recorded `unavailable` with
  a reason, not an error — pass `--fixtures PATH` to load a fixtures file);
  `openrouter` calls a live provider **only** when `--allow-live` is passed
  **and** `OPENROUTER_API_KEY` is set, otherwise extraction is recorded as
  skipped with the reason. Tests never call a live provider.
- Exit codes: `0` when a report was produced (even with per-case stage
  errors), `2` on corpus validation failure or an unwritable output file.

Report shape: `{framework_version, corpus_version,
corpus_has_real_documents, parsers, extractor, cases: [{id, file, sha256,
source_kind, stages: {"ingest", "parse:<parser>", "ocr:<parser>",
"layout:<parser>", "normalization:<parser>", "evidence:<parser>",
"extraction", "validation", "human_intervention"}}], aggregates:
{per_parser: {<parser>: {errors_by_class, evidence rates, latency_p50/p95,
page/item totals}}, extraction: {mode, cases_with_extraction, per_field
TP/FP/FN + precision/recall/F1}, intervention_rate, document_outcomes:
{...}}}` — see "Document-level outcomes" above for the `document_outcomes`
keys and their fraction semantics.

## Adoption gates

DIEF numbers only become release evidence when all of these hold. Until
then, treat every DIEF result as plumbing verification:

1. **Representative corpus** — a `real-*` corpus covering the actual
   document mix (suppliers, layouts, scan quality, born-digital vs scanned,
   multi-page, rotated/skewed, low-contrast), sized and frozen before
   tuning against it. Synthetic-only results never pass this gate.
2. **Field precision/recall thresholds** — per critical field, precision and
   recall (and F1) meet pre-agreed thresholds on the real corpus, with
   money compared Decimal-normalized and dates by ISO value. Wrong values
   count as both FP and FN (see scoring above), so thresholds cannot be met
   by guessing.
3. **Evidence/bbox localization** — `page_match_rate` meets its threshold
   per parser, and where a parser emits bounding boxes, cited evidence is
   checked against box location (DIEF records `items_with_bbox` today;
   box-vs-gold IoU checks join when gold boxes exist in the real corpus).
4. **Multi-column / reading-order checks** — multi-column and multi-page
   cases in the real corpus verify that evidence is found on the cited page
   (`page_match`, not just `found_anywhere`) and that page-2+ evidence
   (e.g. delivery notes) lands on the right page.
5. **Runtime/memory under concurrency** — per-parser `latency_p50/p95` from
   DIEF runs under representative concurrency stay within budget; peak
   memory is measured outside DIEF (OS/container metrics) during the same
   runs. Single-shot local latencies are not evidence for this gate.
6. **Malformed / oversized failure tests** — garbage bytes, truncated
   PDFs, wrong-MIME files, and oversized inputs produce recorded stage
   errors with the expected error class (`config`/`output`/`transient`/
   `unknown`), a produced report, and required human intervention — never
   a crash, a silent empty success, or a fabricated metric.

## Frozen acceptance thresholds (frozen 2026-12-12, pre-corpus)

These thresholds were frozen on **2026-12-12, before any real corpus
existed**, so they cannot have been tuned to corpus results. They are
evaluated against `document_outcomes` and the per-parser/per-field
aggregates of a DIEF run over a representative real corpus (see "Corpus
intake requirements"); synthetic-only runs can never pass them.

| Metric (report key) | Threshold |
| --- | --- |
| `invoice_number` exact-match (`critical_field_exact_match`) | ≥ 0.95 |
| `grand_total` exact-match (`critical_field_exact_match`) | ≥ 0.95 |
| `invoice_date` exact-match | ≥ 0.90 |
| `supplier_gstin` / GSTIN exact-match | ≥ 0.90 |
| `taxable_value` exact-match | ≥ 0.90 |
| Tax components (`cgst`, `sgst`, `igst`/`tax_amount`) exact-match, each | ≥ 0.90 |
| Document-level all-critical-correct (`all_critical_correct_pct`) | ≥ 0.85 |
| Evidence page-match rate (`page_match_rate`) | ≥ 0.95 |
| Bbox localization mean-IoU on evidenced fields | ≥ 0.50 |
| Human intervention rate (`requiring_human_correction_pct` / `intervention_rate`) | ≤ 0.40 |
| Blocked by validation (`blocked_by_validation_pct`) | ≤ 0.25 |
| p95 end-to-end processing (`p95_processing_seconds`) | ≤ 120 s/document |
| Cost per approved document (`cost_per_approved_document_usd`) | ≤ USD 0.05 |

Notes on individual rows:

- Exact-match fields are the per-field fractions in
  `critical_field_exact_match` (money-like values compared
  Decimal-normalized, dates by ISO value). "Tax components" means each of
  `cgst`, `sgst`, and `igst` (or `tax_amount` where a corpus uses it) must
  meet 0.90 individually, not on average.
- **Bbox localization (extension needed):** mean IoU is computed from the
  predicted item bbox vs the gold box for evidenced fields, where the
  corpus provides gold boxes. The corpus format currently stores only
  evidence `source_text` (plus page), so gold boxes must be added to the
  manifest/gold schema before this row can be measured; until then it is
  unmeasured, not passed. DIEF already records `items_with_bbox` per parser.
- **Cost per approved document is tunable**: the USD 0.05 figure is a
  starting budget, flagged as tunable with a dated amendment (below) whose
  rationale is recorded — e.g. a provider price change — rather than a
  permanent constant.

**Amendment rule:** thresholds change only by a dated amendment recorded in
this section together with a founder sign-off note (`amended YYYY-MM-DD:
<change> — <rationale> — founder sign-off: <name>`), and **never after
seeing corpus results for the same corpus version**. Results seen first,
thresholds moved second, is tuning to the test and invalidates the frozen
comparison; a threshold change applies only to corpus versions frozen
after the amendment.

## Files

| File | Role |
| --- | --- |
| `evals/dief/models.py` | `StageRecord`, error classes, framework version |
| `evals/dief/corpus.py` | strict corpus loader (`CorpusError`) |
| `evals/dief/synthetic.py` | deterministic synthetic corpus generator (plumbing only) |
| `evals/dief/runner.py` | stage-by-stage runner + report aggregation |
| `evals/dief/run.py` | `python -m evals.dief.run` CLI shim |
| `scripts/intake_corpus.py` | permissioned intake of one real document into a corpus (provenance + gold, loader-validated) |
| `tests/unit/test_dief.py` | loader, runner, exit-code, and failure-recording tests |


## Statistical confidence (added pre-corpus)

Every proportion in the report is accompanied by its denominator and a
95% Wilson score interval (`*_ci95` keys; per-field exact-match intervals
use per-field eligible-case denominators in
`critical_field_eligible_cases`). A threshold "pass" on a handful of
documents has a wide interval by construction and must not be read as
generalization evidence; sample sizes travel with every percentage.

## Corpus independence and freezing

- The report carries `corpus_composition` over the *selected* cases:
  counts by `source_kind` and split, distinct/duplicate SHA-256 groups,
  distinct suppliers (gold `supplier_name`) with top-supplier share and
  a `dominated_by_single_supplier` flag (≥10 cases and >50% one
  supplier), distinct gold document types, and the corpus manifest
  SHA-256 (`corpus_manifest_sha256`, also top-level). A corpus dominated
  by one supplier/template, or containing duplicate payloads, cannot
  support generalization claims regardless of field scores.
- Freeze discipline: annotate cases with `"split": "dev"` (tuning) or
  `"heldout"` (evaluation) in the manifest, record the manifest hash,
  and evaluate with `--split heldout`. Unsplit cases are excluded by
  any split filter. Thresholds (above) are applied to the held-out run
  unchanged.
- `cost_per_approved_document_usd` counts ALL reported extraction cost
  — successes, failures, and retried attempts (including `cost_usd`
  attached to raised provider errors) — divided by the
  simulated-approved count. Approval/export outcomes remain explicitly
  `simulated` (`approved_metric_kind: "simulated"`); DIEF never executes
  approval or export.
