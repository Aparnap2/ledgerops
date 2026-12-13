# LiteParse OCR Spike

_Status: committed at `557f1e1` (schema plumbing `7138bb1`, migration 0029;
backend-identity follow-up migration 0030). Captured 2026-12-13 on the
dev machine (Python 3.12, `liteparse` 2.23.4, system
`tesseract`/`pdftoppm` present). Founder review: **accept as opt-in;
do not change the default** — evidence supports layout/provenance
capability, not invoice-accuracy improvement._

## Scope and non-goals

This spike proves the plumbing for a second OCR parser behind the existing
`OCRProvider` protocol, without changing approved processing behavior:

- New `LiteParseOCRAdapter`
  (`backend/infrastructure/ai/ocr/liteparse_adapter.py`) maps LiteParse
  pages/items onto `OCRPage`/`OCRTextItem`/`OCRResult` (pages sorted by page
  number — the real library uses `page_num`, handled defensively alongside
  `page_number`; items sorted by `(y, x)`; page text is the item texts joined
  with `\n`, falling back to the page's own `text` when items are missing;
  empty pages are preserved).
- OCR provenance is threaded end to end on the PDF path only:
  `OCRResult.parser_name/parser_version/parser_backend/output_sha256` →
  OpenRouter `_content_parts` →
  `ExtractionMetadata.ocr_parser/ocr_parser_version/ocr_backend/ocr_output_sha256` →
  `extractions.ocr_parser/ocr_parser_version/ocr_backend/ocr_output_sha256` in
  `_persist_extraction` (schema from frozen migrations `0029`+`0030`).
  The backend (`tesseract` vs `ocria-nano`) is persisted as its own field
  so parser identity and execution configuration stay distinct.
  Vision/text paths and `classify()` carry no provenance (`None`), unchanged.
- Selection lives in one place: `factory._ocr_provider_from_settings`.

Non-goals: no default change, no bbox-evidence wiring downstream (today the
OpenRouter layer consumes page *text* only; `OCRTextItem` coordinates exist
at the adapter layer but are not persisted or verified yet), no accuracy
claims, no new infrastructure, no changes to stub behavior.

## How to enable

```bash
uv sync --extra liteparse   # optional dependency; not installed by default
OCR_PROVIDER=liteparse      # default remains tesseract
LITEPARSE_BACKEND=tesseract # default; see below
```

- `OCR_PROVIDER` (`Settings.ocr_provider`, default `"tesseract"`): factory
  matching is case/whitespace-insensitive; `\"tesseract\"` preserves the
  existing provider and its missing-binary `ProviderConfigError`s; unknown
  values raise `ProviderConfigError`. The LiteParse *package* is not needed
  at construction — the import is lazy inside `extract_text`, so selecting
  it never breaks stub/Tesseract deployments or app startup; a missing
  package fails at first parse with a message naming
  `uv sync --extra liteparse`.
- `LITEPARSE_BACKEND` (`Settings.liteparse_backend`, default `"tesseract"`):
  the local tesseract binary (checked via `shutil.which`, mirroring the
  Tesseract adapter). **`"ocria-nano"` is strictly opt-in**: it may need to
  pull/download its model on first use (network, disk, latency, supply-chain
  surface), so it is never the default and the benchmark only touches it
  behind an explicit `--ocria` flag.
- Parse failures (corrupt/unsupported input) raise `ProviderConfigError`
  chained `from None`; error messages never contain document content.

## Provenance fields

| Field | Value |
|---|---|
| `parser_name` | always `"liteparse"` for this adapter |
| `parser_version` | installed distribution version via `importlib.metadata`; `"unknown"` if metadata is unavailable (provenance never fails a parse). The backend is exposed as `LiteParseOCRAdapter.backend`, not encoded in the version string |
| `output_sha256` | SHA-256 of canonical JSON `[{page, text, items:[[text,x,y,w,h],…]},…]` with sorted keys and coordinates **rounded to 2dp in the hash input** — so sub-centipoint float jitter from the native parser does not flip the hash between runs, while any real text/layout change (or parser-version drift) does. It guards against silent output drift; it is not a document byte identity |

## Benchmark (synthetic samples only)

`scripts/benchmark_parsers.py` compares `tesseract` vs
`liteparse(tesseract-backend)` (plus `liteparse(ocria-nano)` only under
`--ocria`, **not run for the capture below**). Metrics: pages, chars and
`text_sha256` over whitespace-normalized joined page text, needle hits
(`Acme Supplies`, `INV-1001`, `118.00`, `2026-12-01`), bbox item count
(0 for Tesseract), elapsed seconds (single run, this machine), error or null.
Exit 0 even when a parser errors — errors are recorded rows.

**Label: plumbing/layout evidence on synthetic samples only — NOT invoice
accuracy.** The gold corpus blocker remains: gold-v1 `content_base64`
values are 18–26 byte invalid-PDF placeholders (they key stub fixtures by
SHA; they are not parseable documents), so both parsers error on them.
That is a corpus defect, not evidence about either parser on real documents.

| Sample | Parser | Pages | Chars | Needles | BBox items | Elapsed (s) | Error |
|---|---|---|---|---|---|---|---|
| gold-v1:gold-001… (18 B) | tesseract | – | – | 0/4 | 0 | 0.010 | ProviderError: pdftoppm syntax errors |
| gold-v1:gold-001… (18 B) | liteparse-tesseract | – | – | 0/4 | 0 | 0.015 | ProviderConfigError: failed to parse |
| gold-v1:gold-002… (18 B) | tesseract | – | – | 0/4 | 0 | 0.009 | ProviderError: pdftoppm syntax errors |
| gold-v1:gold-002… (18 B) | liteparse-tesseract | – | – | 0/4 | 0 | 0.001 | ProviderConfigError: failed to parse |
| gold-v1:gold-003… (26 B) | tesseract | – | – | 0/4 | 0 | 0.009 | ProviderError: pdftoppm syntax errors |
| gold-v1:gold-003… (26 B) | liteparse-tesseract | – | – | 0/4 | 0 | 0.001 | ProviderConfigError: failed to parse |
| gold-v1:gold-004… (26 B) | tesseract | – | – | 0/4 | 0 | 0.009 | ProviderError: pdftoppm syntax errors |
| gold-v1:gold-004… (26 B) | liteparse-tesseract | – | – | 0/4 | 0 | 0.001 | ProviderConfigError: failed to parse |
| synthetic-born-digital-pdf (2 pp, 1014 B) | tesseract | 2 | 115 | 4/4 | 0 | 0.830 | – |
| synthetic-born-digital-pdf (2 pp, 1014 B) | liteparse-tesseract | 2 | 115 | 4/4 | 6 | 0.305 | – |
| synthetic-rendered-png | both | – | – | – | – | – | skipped: Pillow (PIL) not available in this environment |

Born-digital detail: both parsers produced byte-identical normalized text
(`text_sha256 a9c8ecac0209…`, 115 chars, all 4 needles); only LiteParse
returned layout items (6 boxes across 2 pages) and is recorded with
`parser_version 2.23.4`, `output_sha256 11cd02d6117e0e06…`. The elapsed gap
on this sample mostly reflects embedded-text extraction vs
rasterize-then-OCR; it is **not** OCR-speed evidence for scanned pages.

Verification at capture time: `ruff check`/`ruff format --check` clean on
owned files, `mypy --strict` clean on `backend/infrastructure/ai`,
`apps/worker/processing_tasks.py`, `backend/infrastructure/config.py`, and
`pytest tests/unit/test_liteparse_adapter.py
tests/unit/test_openrouter_adapter.py tests/integration/test_openrouter_pipeline.py -q`
→ 65 passed (13 LiteParse tests, real-parse included via
`uv sync --extra liteparse`).

## Risks

- **Native binary wheel / platform**: LiteParse ships a compiled (Rust)
  extension; wheel availability varies by platform/arch/glibc and version.
  The lazy import + `uv sync --extra liteparse` error message contain this,
  but a platform without a wheel cannot opt in at all.
- **Model pull (`ocria-nano`)**: first use may download a model — network
  egress, disk, cold-start latency, and pinning/reproducibility questions.
  Kept behind `LITEPARSE_BACKEND=ocria-nano` + benchmark `--ocria` only.
- **Output nondeterminism across parser versions/runs**: layout ordering,
  item splitting, and float coordinates can drift between releases.
  `output_sha256` makes drift *visible* in stored provenance (and the
  benchmark's normalized-text hash makes text drift visible), but does not
  prevent it; pin the version and re-run the benchmark on upgrades.
- **Reading order is a heuristic**: items are sorted by `(y, x)`, which is
  not proof of semantic reading order for multi-column invoices, dense
  tables, or wrapped line items. OpenRouter consumes the reconstructed
  page *text* (not the boxes), so an ordering mistake affects extraction
  before bbox evidence is ever used downstream. Explicit evaluation item
  for the representative corpus (row/column preservation checks).
- **Born-digital shortcut**: for PDFs with embedded text the parser may not
  OCR at all, so born-digital results flatter both speed and accuracy vs
  scanned invoices. Scanned/sampled evidence is required before any claim.
- **Coordinates are parser-native points** (PDF points, top-left origin) and
  are currently unused downstream; treating them as evidence before
  validating them would be a category error.

## Adoption gate criteria (all required before any default change)

1. **Representative corpus first**: real (incl. scanned) invoices with
   field-level ground truth — replacing/supplementing the placeholder
   gold bytes is a precondition, not a follow-up.
2. **Field accuracy**: extraction accuracy (end-to-end through the
   OpenRouter path) at least on par with the Tesseract baseline within
   thresholds frozen *before* the evaluation run; per-parser provenance
   (`ocr_output_sha256`) recorded for every scored extraction.
3. **Evidence bbox correctness**: if/when boxes are wired into evidence
   verification, localization correctness on the corpus (e.g. box contains
   the cited `source_text`) measured, not assumed from item presence.
4. **Runtime budgets**: per-page p95 latency/memory on scanned pages under
   worker limits, cold-start (incl. any model pull) excluded or explicitly
   budgeted, `num_workers` behavior under Celery concurrency re-checked.
5. **Fallback intact**: default remains Tesseract until the gate passes;
   missing package/binary/model failures stay `ProviderConfigError` with no
   content leakage, and disabling the opt-in restores today's behavior
   byte-for-byte (null provenance on the Tesseract path).

## Recommendation

Keep LiteParse **opt-in** (`OCR_PROVIDER=liteparse`,
`LITEPARSE_BACKEND=tesseract`) behind the provenance plumbing this spike
adds. Do not change the default, do not enable `ocria-nano` by default, and
do not claim accuracy or speed wins from this synthetic benchmark. Next
step if pursued: build the representative scanned-invoice corpus and run
the adoption gate above.
