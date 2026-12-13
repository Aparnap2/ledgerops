# LedgerOps AI Evaluation

_Purpose: what the eval harness proves, what it does not, and what a
production corpus must contain before any accuracy number may be quoted.
Harness: `evals/` (`run.py`, `dataset.py`, `metrics.py`); dataset
`evals/datasets/gold-v1.json` + `gold-v1.fixtures.json`. See also
[DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md) §9
(evaluation honesty) — this page mirrors it, it does not soften it._

## Honesty statement (read first)

`gold-v1` is a **synthetic plumbing fixture set, not a production
accuracy measurement**. Each case's expected extraction *is* its stub
fixture's `extraction_json`, so a correct harness scores 100% on present
fields by construction. It proves dataset loading, metric arithmetic,
classification gating, and stub-fixture fidelity — nothing about real
document extraction quality. The one live-provider smoke call completed
under Gate V proved connectivity only. **No production extraction
accuracy has been measured yet** (Workstream D corpus does not exist).

## Harness

```bash
uv run python -m evals.run --dataset gold-v1                 # stub (default)
uv run python -m evals.run --dataset gold-v1 --output report.json
uv run python -m evals.run --dataset gold-v1 --provider openrouter   # live, budget-gated
```

- Exit `0` = report produced (also written to `--output`); `2` = dataset/
  fixtures/provider construction failed.
- Never in the dev loop: `eval` is a separate pytest marker and the
  nightly CI workflow runs stub-only (see [TEST_PLAN.md](TEST_PLAN.md)).
- Dataset format is strict (unknown/missing keys rejected; unique case
  ids and SHA-256s; `expected` validated as `EvidencedInvoiceExtraction`).
  Cases are keyed by content SHA-256; raw bytes are **not** stored for
  stub scoring, but a case may carry `content_base64` (loader verifies
  its SHA-256 matches) which the `--provider` mode requires.

## gold-v1 contents (4 cases, verified in `evals/datasets/gold-v1.json`)

| Case | Expected type | Notes |
|---|---|---|
| `gold-001-confident-purchase-invoice` | `PURCHASE_INVOICE` | confident fixture; one case reuses pipeline-test PDF bytes |
| `gold-002-confident-purchase-invoice` | `PURCHASE_INVOICE` | confident fixture |
| `gold-003-low-confidence-purchase-invoice` | `PURCHASE_INVOICE` | fixture confidence 0.5 → classification gate maps predicted type to `UNKNOWN` (scored as missed) while extraction fields are still scored against the parsed fixture |
| `gold-004-unknown-content` | `UNKNOWN` | no fixture entry |

## Metrics reported (`evals/metrics.py:aggregate`)

| Metric | Definition |
|---|---|
| `per_field{field: {correct, total, accuracy}}` | exact value match (canonicalised: Decimal/Money numeric + currency, dates ISO, strings exact) over fields present on either side; both-absent unscored; `accuracy=null` when total 0 |
| `classification{correct, total, accuracy, false_positive, missed}` | false positive = expected outside invoice family, predicted inside; missed = expected inside, predicted `UNKNOWN`/unsupported. Wrong-but-in-family is incorrect but neither |
| `evidence_coverage` | over expected fields with value+page, fraction whose prediction has a page; `null` if none |
| `gstin_valid_rate` | fraction of predicted supplier GSTINs matching the GSTIN shape; `null` if none predicted |
| `line_items{expected_total, predicted_total, exact_matches}` | positional `InvoiceLine` equality, summed |
| `cost_total_usd`, `cost_missing_rate` | summed per-case provider cost (string Decimal) and fraction of cases missing cost; `null` when no costs |
| `latency_p50`, `latency_p95` | nearest-rank over reported per-case latencies; `null` when none |
| `failure_rate_by_kind` | per-case `failure_kind` counts (provider mode; e.g. exception class names, `MissingContent`) |
| `case_results[]` | per-case types, correctness flags, per-field booleans, `prediction_error`, cost/latency/failure kind |

In `--provider openrouter` mode the report additionally carries
`provider`, `model`, `schema_version`, `dataset_version` provenance.
Per-case provider failures are recorded and scoring continues; a case
gated out by classification carries no extraction (fields score as
misses against the empty evidenced extraction).

## Provider mode and determinism

- `--provider openrouter` builds the extractor through the same factory
  as production (`backend/infrastructure/ai/factory.py`) with
  `OPENROUTER_API_KEY` from env; it performs real paid calls — manual,
  budget-gated, never in CI/nightly (nightly is stub-only).
- The stub runner replicates classify/extract over fixtures keyed by
  SHA-256 (byte-keyed entry points cannot be called without stored
  content) — see `evals/run.py:_predict`. Two axes (classification,
  extraction) are scored independently, mirroring the pipeline.
- All dev-loop tests pin the stub: `tests/conftest.py` scrubs
  `AI_PROVIDER`/`OPENROUTER_API_KEY` per test. Recorded provider
  cassettes live at `tests/fixtures/cassettes/openrouter/{classify,extract}.json`
  for contract tests.

## What a production corpus requires (before quoting accuracy)

Per [DATA_INTEGRITY_ARCHITECTURE.md](DATA_INTEGRITY_ARCHITECTURE.md) §9 and
spec §12.6 quality gates (proposed thresholds, not benchmarks): a
representative corpus of real scans — multi-page, tables, poor quality,
rotated/skewed pages, varied vendors/layouts — with hand-authored
expected extractions (never generated from the code under test), run
through the protocol path (`--provider`) reporting per-field accuracy,
evidence grounding (page/source-text agreement), latency
p50/p95, cost per document and failure kinds, plus routing accuracy and
duplicate precision. Until that corpus exists, field confidence from any
provider must be treated as advisory only, and no automation level may
be raised on provider quality. Proposed pilot thresholds (spec §12.6):
≥99% ingestion of supported valid files, ≥95% required-field exact
match, ≥98% critical monetary-field exact match, ≥99% routing precision,
≥95% duplicate precision, 100% audit coverage of critical transitions,
0 unauthorized cross-tenant accesses, 0 unapproved exports — these are
pilot gates to measure against, not results.
