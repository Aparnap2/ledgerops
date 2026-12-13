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
TP/FP/FN + precision/recall/F1}, intervention_rate}}`.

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

## Files

| File | Role |
| --- | --- |
| `evals/dief/models.py` | `StageRecord`, error classes, framework version |
| `evals/dief/corpus.py` | strict corpus loader (`CorpusError`) |
| `evals/dief/synthetic.py` | deterministic synthetic corpus generator (plumbing only) |
| `evals/dief/runner.py` | stage-by-stage runner + report aggregation |
| `evals/dief/run.py` | `python -m evals.dief.run` CLI shim |
| `tests/unit/test_dief.py` | loader, runner, exit-code, and failure-recording tests |
