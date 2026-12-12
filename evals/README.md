# Evaluation harness (T-2.6)

Gold-dataset evaluation for document classification + evidenced extraction,
scored against the deterministic stub provider's fixtures.

> **Never in the dev loop; nightly/manual only.** Evals are a separate
> pipeline (cf. the `eval` pytest marker): run them explicitly, not as part
> of `pytest tests/unit` gate runs during development.

## Purpose

`gold-v1` is a regression gold set for the stub: each case's expected
extraction is exactly its stub fixture's `extraction_json`, so a correct
harness scores 100% on every present field. That pins dataset/metrics/runner
behaviour without any model in the loop. The gold eval therefore measures
**stub/fixture fidelity** — classification gating, fixture lookup by content
SHA-256, schema validation, and metric arithmetic. Real-provider evals
(same datasets/metrics, live extractor) come after Gate V.

## Command

```bash
uv run python -m evals.run --dataset gold-v1            # JSON report to stdout
uv run python -m evals.run --dataset gold-v1 --output report.json
```

Exit code `0` means a report was produced (the `--output` file, when given,
receives the same JSON that is printed); `2` means the dataset/fixtures
could not be loaded. Datasets resolve relative to this package:
`evals/datasets/{name}.json` + `evals/datasets/{name}.fixtures.json`.

## Dataset format

`{name}.json` (loader rejects unknown/missing keys everywhere):

```json
{
  "name": "gold-v1",
  "version": 1,
  "cases": [
    {
      "id": "gold-001-confident-purchase-invoice",
      "sha256": "<64 lowercase hex chars: SHA-256 of the document content>",
      "filename": "bill.pdf",
      "mime_type": "application/pdf",
      "expected_document_type": "PURCHASE_INVOICE",
      "expected": { "<EvidencedInvoiceExtraction JSON>" }
    }
  ]
}
```

Raw bytes are not stored: a case is keyed by `sha256` (its content digest),
which is also the key scheme of the stub fixtures file (`{name}.fixtures.json`,
standard stub format: `sha256 -> {document_type, confidence, extraction_json}`,
where `extraction_json` is a raw JSON *string*). Case ids and digests must be
unique within a dataset. `expected` is validated as
`EvidencedInvoiceExtraction`; values are compared via `.value`.

`gold-v1` cases: two confident `PURCHASE_INVOICE` cases (one reuses the
extraction-pipeline integration test's PDF bytes), one low-confidence
`PURCHASE_INVOICE` (fixture confidence `0.5`), and one unknown-content case
(expected `UNKNOWN`, no fixture entry).

## How a case is scored

The runner replicates the stub's classify/extract logic over the fixture for
the case's digest (the byte-keyed stub entry points cannot be called without
stored content):

- **Classification** follows the backend gate: a fixture type that
  `classify_outcome` maps to `REVIEW_REQUIRED` (auto-processable type below
  the 0.80 confidence threshold) has effective predicted type `UNKNOWN`, so
  the low-confidence gold case counts as **missed**. Unsupported types keep
  their raw predicted type. Missing/malformed/invalid fixtures predict
  `UNKNOWN` with no extraction and a `prediction_error` in the per-case
  results (in the real pipeline those documents would park in review or fail).
- **Extraction** fields are still scored against the parsed fixture
  extraction even when classification is gated — the two axes are reported
  independently, as in the pipeline's classification/extraction stages.

## Metric definitions (`evals/metrics.py`)

- **Field comparison** (`compare_field`): exact match on value only,
  canonicalised. `Decimal`/`Money` amounts compare numerically
  (`118.00` == `118.0`); `Money` also compares currency; dates compare by
  ISO form; strings compare exactly. `None` never matches a present value.
- **`per_field`** `{field: {correct, total, accuracy}}`: a field counts
  toward a case's total when present (value not `None`) in the expected or
  predicted extraction; both-absent fields are unscored. Date/amount fields
  (`invoice_date`, `grand_total`, ...) are ordinary entries here. A `None`
  prediction scores as the empty evidenced extraction. `accuracy` is `null`
  when `total` is 0.
- **`classification`** `{correct, total, accuracy, false_positive, missed}`:
  `false_positive` = expected non-invoice-family but predicted invoice-family;
  `missed` = expected invoice-family but predicted `UNKNOWN`/unsupported.
  Invoice family = {PURCHASE_INVOICE, SALES_INVOICE, CREDIT_NOTE, DEBIT_NOTE,
  RECEIPT}. A wrong-but-in-family type is incorrect but neither.
- **`evidence_coverage`**: over expected fields carrying both a value and a
  page, the fraction whose predicted evidence has a page; `null` if none.
- **`gstin_valid_rate`**: among cases predicting a `supplier_gstin`, the
  fraction matching `^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z][1-9A-Z]Z[0-9A-Z]$`;
  `null` if no case predicts one.
- **`line_items`** `{expected_total, predicted_total, exact_matches}`:
  line counts, and positionally-equal `InvoiceLine` matches per case, summed.
- **`cases`**: number of scored cases. The runner additionally emits
  `dataset`, `version`, and per-case `case_results` (types, correctness
  flags, per-field booleans, `prediction_error`).

Unit tests for the loader, metrics, and CLI live in
`tests/unit/test_evals.py`.
