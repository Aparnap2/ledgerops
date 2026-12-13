"""DIEF runner: evaluate the transformation chain stage by stage.

Usage::

    uv run python -m evals.dief.run --corpus DIR \\
        --parsers tesseract[,liteparse] --extractor none|stub|openrouter \\
        [--allow-live] [--fixtures PATH] --output FILE

Pipeline per case: ingest (bytes + SHA-256 + magic-byte MIME sniff) ->
parse/OCR per requested parser (existing adapters only) -> layout metrics ->
whitespace normalization -> gold-evidence preservation -> extraction
(optional) -> pure validation rules (optional, only with an extraction) ->
derived human-intervention flag. Every stage emits a
:class:`~evals.dief.models.StageRecord`; see
``docs/DOCUMENT_INTELLIGENCE_EVALUATION.md`` for the report schema.

This module never changes production behaviour: it only *reads* through the
existing OCR/extractor/validation APIs. ``--extractor openrouter`` calls a
live provider only when ``--allow-live`` is passed AND ``OPENROUTER_API_KEY``
is set; otherwise the extraction stage is recorded as skipped with a reason.
Exit code 0 means a report was produced (per-case stage errors are recorded
in the report, not raised); 2 means the corpus failed validation or the
report could not be written.
"""

import argparse
import hashlib
import importlib.metadata
import json
import math
import os
import shutil
import subprocess
import sys
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import date
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from typing import Any, Literal, cast

from contracts.extraction.models import (
    DocumentType,
    EvidencedInvoiceExtraction,
    InvoiceExtraction,
    Money,
)
from pydantic import SecretStr

from backend.infrastructure.ai import factory
from backend.infrastructure.ai.ocr.liteparse_adapter import LiteParseOCRAdapter
from backend.infrastructure.ai.ocr.tesseract import TesseractOCRProvider
from backend.infrastructure.ai.protocols import (
    DocumentExtractor,
    OCRProvider,
    OCRResult,
    ProviderConfigError,
    ProviderError,
    ProviderOutputError,
    ProviderRateLimited,
    ProviderUnavailable,
)
from backend.infrastructure.ai.stub import StubExtractor
from backend.infrastructure.config import Settings, get_settings
from backend.validation.engine import ValidationEngine
from backend.validation.registry import RULESET_VERSION, ValidationContext
from backend.validation.rules import build_default_engine
from evals.dief.corpus import CorpusError, load_corpus
from evals.dief.models import (
    ERROR_CLASSES,
    FRAMEWORK_VERSION,
    ErrorClass,
    StageRecord,
)

__all__ = [
    "build_report",
    "evaluate_corpus",
    "infer_mime_type",
    "main",
    "parse_parser_names",
    "run_corpus",
]

ExtractorMode = Literal["none", "stub", "openrouter"]
_EXTRACTOR_MODES: tuple[ExtractorMode, ...] = ("none", "stub", "openrouter")
_PARSER_NAMES: tuple[str, ...] = ("tesseract", "liteparse")
_MONEY_FIELDS: frozenset[str] = frozenset(
    {"taxable_value", "cgst", "sgst", "igst", "grand_total", "tax_amount"}
)
_ERROR_TEXT_LIMIT = 500


def _sha256_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def _sha256_json(payload: Any) -> str:
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _normalize_text(text: str) -> str:
    """Whitespace-collapsed, casefolded text used for evidence containment."""
    return " ".join(text.casefold().split())


def _error_text(exc: BaseException) -> str:
    """Bounded ``TypeName: message`` rendering for a stage error."""
    return f"{type(exc).__name__}: {exc}"[:_ERROR_TEXT_LIMIT]


def _error_class(exc: BaseException) -> ErrorClass:
    """Map provider errors to DIEF classes (config/output/transient/unknown)."""
    if isinstance(exc, ProviderConfigError):
        return "config"
    if isinstance(exc, ProviderOutputError):
        return "output"
    if isinstance(exc, (ProviderUnavailable, ProviderRateLimited)):
        return "transient"
    return "unknown"


def _build_error_class(exc: BaseException) -> ErrorClass:
    """Provider failures keep their class; construction failures are config."""
    if isinstance(exc, ProviderError):
        return _error_class(exc)
    return "config"


def infer_mime_type(*, filename: str, content: bytes) -> str:
    """MIME type from magic bytes, filename extension as fallback.

    Mirrors ``_infer_mime_type`` in the OpenRouter adapter (PDF/PNG/JPEG/GIF/
    WebP signatures win; extension fallback for synthetic/fixture bytes).
    """
    if content.startswith(b"%PDF"):
        return "application/pdf"
    if content.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if content.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    if content.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif"
    if len(content) >= 12 and content[:4] == b"RIFF" and content[8:12] == b"WEBP":
        return "image/webp"
    lowered = filename.lower()
    if lowered.endswith(".png"):
        return "image/png"
    if lowered.endswith((".jpg", ".jpeg")):
        return "image/jpeg"
    if lowered.endswith(".gif"):
        return "image/gif"
    if lowered.endswith(".webp"):
        return "image/webp"
    if lowered.endswith(".pdf"):
        return "application/pdf"
    return "application/octet-stream"


def parse_parser_names(raw: str | Sequence[str]) -> tuple[str, ...]:
    """Normalise a parser selection (``"tesseract,liteparse"`` or sequence).

    Raises ``ValueError`` for an empty selection or an unknown parser name.
    """
    parts: list[str] = []
    if isinstance(raw, str):
        parts = [part.strip().lower() for part in raw.split(",")]
    else:
        parts = [str(part).strip().lower() for part in raw]
    names = tuple(dict.fromkeys(part for part in parts if part))
    if not names:
        raise ValueError("at least one parser must be selected")
    unknown = [name for name in names if name not in _PARSER_NAMES]
    if unknown:
        raise ValueError(
            f"unknown parser(s): {', '.join(unknown)} (supported: {', '.join(_PARSER_NAMES)})"
        )
    return names


@lru_cache(maxsize=16)
def _binary_version(binary: str) -> str:
    """First line of ``<binary> --version``, or ``"unknown"`` when unavailable."""
    resolved = shutil.which(binary)
    if resolved is None:
        return "unknown"
    try:
        # argv list, shell=False; binary is trusted local configuration.
        completed = subprocess.run(  # noqa: S603
            [resolved, "--version"],
            shell=False,
            check=False,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        )
    except (OSError, subprocess.TimeoutExpired):
        return "unknown"
    first_line = (completed.stdout or completed.stderr or "").strip().splitlines()
    return first_line[0].strip() if first_line else "unknown"


def _liteparse_version() -> str:
    """Installed ``liteparse`` distribution version, or ``"unknown"``."""
    try:
        return importlib.metadata.version("liteparse")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


@dataclass(frozen=True)
class _ParserSpec:
    """One requested parser: report key, live adapter, and version label."""

    name: str
    provider: OCRProvider
    transformation_version: str


def _build_parsers(
    names: tuple[str, ...],
    providers: Mapping[str, OCRProvider] | None,
) -> list[_ParserSpec]:
    """Build adapters for ``names`` (injected ``providers`` win, for tests)."""
    specs: list[_ParserSpec] = []
    for name in names:
        if providers is not None and name in providers:
            specs.append(
                _ParserSpec(
                    name=name,
                    provider=providers[name],
                    transformation_version=_default_transformation_version(name),
                )
            )
        elif name == "tesseract":
            specs.append(
                _ParserSpec(
                    name=name,
                    provider=TesseractOCRProvider(),
                    transformation_version=_default_transformation_version(name),
                )
            )
        else:
            specs.append(
                _ParserSpec(
                    name=name,
                    provider=LiteParseOCRAdapter(backend="tesseract"),
                    transformation_version=_default_transformation_version(name),
                )
            )
    return specs


def _default_transformation_version(parser_name: str) -> str:
    """Parser name+version+backend label used before/independent of a result."""
    if parser_name == "liteparse":
        return f"liteparse/{_liteparse_version()} (backend=tesseract)"
    return (
        f"tesseract/{_binary_version('tesseract')} "
        "(backend=tesseract-binary, lang=eng, psm=6, dpi=200)"
    )


def _result_transformation_version(spec: _ParserSpec, result: OCRResult) -> str:
    """Provenance label from an OCRResult when the parser provides one."""
    if result.parser_name:
        version = result.parser_version or "unknown"
        backend = result.parser_backend or "unknown"
        return f"{result.parser_name}/{version} (backend={backend})"
    return spec.transformation_version


def _canonical_pages_sha(result: OCRResult) -> str:
    """Fallback output digest over canonical page text/items."""
    payload = [
        {
            "page": page.page_number,
            "text": page.text,
            "items": [
                [
                    item.text,
                    round(item.x, 2),
                    round(item.y, 2),
                    round(item.width, 2),
                    round(item.height, 2),
                ]
                for item in (page.items or ())
            ],
        }
        for page in result.pages
    ]
    return _sha256_json(payload)


@dataclass
class _ExtractorBundle:
    """Whole-run extraction wiring: live extractor or a recorded reason."""

    mode: ExtractorMode
    extractor: DocumentExtractor | None
    transformation_version: str
    unavailable_reason: str | None = None
    build_error: str | None = None
    build_error_class: ErrorClass | None = None


def _build_extractor(
    mode: ExtractorMode,
    *,
    parser_names: tuple[str, ...],
    allow_live: bool,
    fixtures_path: str | Path | None,
) -> _ExtractorBundle:
    """Build the requested extractor through the existing factory seams."""
    if mode == "none":
        return _ExtractorBundle(
            mode=mode,
            extractor=None,
            transformation_version="extractor=none",
            unavailable_reason="not requested",
        )
    if mode == "stub":
        transformation = "stub/stub-fixture-v1 (provider=stub)"
        try:
            settings = Settings(
                ai_provider="stub",
                extraction_fixture_path=(str(fixtures_path) if fixtures_path is not None else None),
            )
            extractor = factory.extractor_from_settings(settings)
        except (OSError, ProviderError, RuntimeError, ValueError) as exc:
            return _ExtractorBundle(
                mode=mode,
                extractor=None,
                transformation_version=transformation,
                build_error=_error_text(exc),
                build_error_class=_build_error_class(exc),
            )
        return _ExtractorBundle(
            mode=mode, extractor=extractor, transformation_version=transformation
        )

    # openrouter: live calls are doubly gated and never happen by default.
    transformation = "openrouter (not invoked)"
    if not allow_live:
        return _ExtractorBundle(
            mode=mode,
            extractor=None,
            transformation_version=transformation,
            unavailable_reason="live extraction not allowed (pass --allow-live)",
        )
    api_key = os.environ.get("OPENROUTER_API_KEY", "")
    if not api_key:
        return _ExtractorBundle(
            mode=mode,
            extractor=None,
            transformation_version=transformation,
            unavailable_reason="OPENROUTER_API_KEY is not set",
        )
    model_name = ""
    try:
        base_settings = get_settings()
        model_name = os.environ.get("MODEL_NAME") or base_settings.model_name
        update: dict[str, Any] = {
            "ai_provider": "openrouter",
            "openrouter_api_key": SecretStr(api_key),
            "model_name": model_name,
            "ocr_provider": "liteparse" if "liteparse" in parser_names else "tesseract",
        }
        settings = base_settings.model_copy(update=update)
        extractor = factory.extractor_from_settings(settings)
    except (OSError, ProviderError, RuntimeError, ValueError) as exc:
        return _ExtractorBundle(
            mode=mode,
            extractor=None,
            transformation_version=transformation,
            build_error=_error_text(exc),
            build_error_class=_build_error_class(exc),
        )
    served = getattr(extractor, "model", None)
    model_label = served if isinstance(served, str) and served else (model_name or "unknown")
    return _ExtractorBundle(
        mode=mode,
        extractor=extractor,
        transformation_version=f"openrouter/{model_label}",
    )


def _decimal_canonical(value: Decimal) -> str:
    if value == 0:
        return "0"
    return format(value.normalize(), "f")


def _canonical_predicted(value: object) -> str | None:
    """Canonical string for a predicted evidenced value (None when absent)."""
    if value is None:
        return None
    if isinstance(value, Money):
        return _decimal_canonical(value.amount)
    if isinstance(value, Decimal):
        return _decimal_canonical(value)
    if isinstance(value, date):
        return value.isoformat()
    return str(value)


def _canonical_gold(field_name: str, gold_value: str, predicted_value: object) -> str:
    """Canonical gold string; Decimal-normalised for money/Decimal fields."""
    if field_name in _MONEY_FIELDS or isinstance(predicted_value, (Money, Decimal)):
        try:
            return _decimal_canonical(Decimal(gold_value))
        except InvalidOperation:
            return gold_value
    return gold_value


def _predicted_canonical_map(
    extraction: EvidencedInvoiceExtraction,
) -> dict[str, str | None]:
    """Every evidenced scalar field (except ``lines``) mapped to canonical text."""
    result: dict[str, str | None] = {}
    for field_name in EvidencedInvoiceExtraction.model_fields:
        if field_name == "lines":
            continue
        evidence = getattr(extraction, field_name, None)
        value = getattr(evidence, "value", None)
        result[field_name] = _canonical_predicted(value)
    return result


def _plain_extraction(evidenced: EvidencedInvoiceExtraction) -> InvoiceExtraction:
    """Unwrap an evidenced extraction to the plain model the rules consume."""
    return InvoiceExtraction(
        supplier_name=evidenced.supplier_name.value,
        supplier_gstin=evidenced.supplier_gstin.value,
        buyer_name=evidenced.buyer_name.value,
        buyer_gstin=evidenced.buyer_gstin.value,
        invoice_number=evidenced.invoice_number.value,
        invoice_date=evidenced.invoice_date.value,
        due_date=evidenced.due_date.value,
        currency=evidenced.currency.value or "INR",
        taxable_value=evidenced.taxable_value.value,
        cgst=evidenced.cgst.value,
        sgst=evidenced.sgst.value,
        igst=evidenced.igst.value,
        grand_total=evidenced.grand_total.value,
        lines=evidenced.lines,
    )


def _skipped(
    stage: str,
    *,
    reason: str,
    input_sha256: str | None = None,
    transformation_version: str | None = None,
    extra_metrics: Mapping[str, Any] | None = None,
) -> StageRecord:
    """A skipped-stage record carrying its reason (never an error_class)."""
    metrics: dict[str, Any] = {"reason": reason}
    if extra_metrics:
        metrics.update(extra_metrics)
    return StageRecord(
        stage=stage,
        status="skipped",
        input_sha256=input_sha256,
        transformation_version=transformation_version,
        metrics=metrics,
    )


def _wilson_interval(successes: int, total: int) -> list[float] | None:
    """95% Wilson score interval for a proportion (None when total == 0).

    Percentages from tiny corpora are weak evidence; every reported
    proportion carries its interval + denominator so a pass on a handful
    of documents cannot be mistaken for generalization.
    """
    if total <= 0:
        return None
    z = 1.959964
    p_hat = successes / total
    denom = 1.0 + z * z / total
    centre = (p_hat + z * z / (2.0 * total)) / denom
    margin = (z / denom) * math.sqrt((p_hat * (1.0 - p_hat) + z * z / (4.0 * total)) / total)
    return [round(max(0.0, centre - margin), 6), round(min(1.0, centre + margin), 6)]


def _percentile(values: Sequence[int], percentile: float) -> int | None:
    """Nearest-rank percentile, or None for an empty sample."""
    if not values:
        return None
    ordered = sorted(values)
    rank = math.ceil(percentile / 100 * len(ordered))
    return ordered[max(rank, 1) - 1]


def _fraction(count: int, total: int) -> float | None:
    """Fraction ``count/total``, or None only when ``total`` is zero.

    Despite the ``*_pct`` key names in ``document_outcomes``, DIEF reports
    fractions in ``[0, 1]`` (consistent with the pre-existing
    ``intervention_rate``). A zero numerator over a non-zero total is exactly
    ``0.0`` — e.g. when extraction was unavailable for every case,
    ``all_critical_correct_pct`` and the simulated-approved fractions are
    ``0.0``, not null. Null is reserved for the (loader-unreachable) empty
    corpus, where no denominator exists at all.
    """
    return (count / total) if total else None


def _case_processing_ms(stages: Mapping[str, Mapping[str, Any]]) -> int:
    """Per-case processing time: sum of executed stages' ``latency_ms``.

    Stages that were skipped or carry no latency contribute zero. The
    ``parse:<parser>`` / ``ocr:<parser>`` pair shares a single adapter
    execution and its latency (see the stage table in
    ``docs/DOCUMENT_INTELLIGENCE_EVALUATION.md``), so the ``ocr:`` record is
    not counted again when its ``parse:`` counterpart is present — counting
    both would double-count one execution.
    """
    total_ms = 0
    for stage_name, record in stages.items():
        if stage_name.startswith("ocr:") and f"parse:{stage_name.removeprefix('ocr:')}" in stages:
            continue
        latency_ms = record.get("latency_ms")
        if isinstance(latency_ms, int) and not isinstance(latency_ms, bool):
            total_ms += latency_ms
    return total_ms


def _prf(tp: int, fp: int, fn: int) -> tuple[float | None, float | None, float | None]:
    """Precision/recall/F1 from TP/FP/FN counts (None on zero denominators)."""
    precision = (tp / (tp + fp)) if (tp + fp) else None
    recall = (tp / (tp + fn)) if (tp + fn) else None
    if precision is None or recall is None:
        f1: float | None = None
    elif precision + recall == 0:
        f1 = 0.0
    else:
        f1 = 2 * precision * recall / (precision + recall)
    return precision, recall, f1


def run_corpus(
    corpus_dir: str | Path,
    *,
    parsers: str | Sequence[str] = ("tesseract",),
    extractor: ExtractorMode = "none",
    allow_live: bool = False,
    fixtures_path: str | Path | None = None,
    providers: Mapping[str, OCRProvider] | None = None,
    split: str | None = None,
) -> dict[str, Any]:
    """Run DIEF over a corpus directory and return the report dict.

    ``CorpusError`` propagates for an invalid corpus (the CLI maps it to
    exit 2). Per-case stage failures are recorded in the report, never
    raised. ``providers`` is a test seam mapping parser names to adapters.

    The aggregates carry a ``document_outcomes`` block. **Every ``*_pct``
    value there is a fraction in ``[0, 1]``**, not a percentage — the names
    are kept for readability and the semantics match the pre-existing
    ``intervention_rate`` (``requiring_human_correction_pct`` is that same
    rate, also kept under its original key). Denominators are ``cases_total``
    for every fraction except ``critical_field_exact_match``, whose
    denominator is per-field (cases with an extraction and gold for that
    field). When extraction was unavailable for every case, the
    all-critical-correct and simulated-approved fractions are ``0.0`` (not
    null) and the per-field rates are null. The ``simulated_*`` keys are
    **SIMULATED**: DIEF is an offline harness and executes no approval or
    export — a case counts as simulated-approved when extraction was
    available, validation passed (no validation issues), and every gold
    critical field matched exactly; ``simulated_approved_and_exported_pct``
    counts that same set because export would be deterministic from the
    approved snapshot. ``cost_per_approved_document_usd`` is the total
    extraction cost reported by providers (Decimal sum over ALL cases that
    reported ``cost_usd`` -- successes, failures and retried attempts
    alike, including ``cost_usd`` attached to raised provider errors)
    divided by the simulated-approved count, and is
    null when that count is zero or no case reported any cost.
    """
    if split not in (None, "dev", "heldout"):
        raise ValueError(f"unknown split {split!r} (supported: dev, heldout)")
    if extractor not in _EXTRACTOR_MODES:
        raise ValueError(
            f"unknown extractor mode {extractor!r} (supported: {', '.join(_EXTRACTOR_MODES)})"
        )
    parser_names = parse_parser_names(parsers)
    corpus = load_corpus(corpus_dir)
    # Freeze discipline: dev (tuning) and heldout (evaluation) splits are
    # selected here, never mixed silently. Unsplit cases are excluded
    # whenever a split filter is given.
    selected_cases = tuple(c for c in corpus.cases if split is None or c.split == split)
    manifest_sha256 = _sha256_bytes((corpus.directory / "manifest.json").read_bytes())
    specs = _build_parsers(parser_names, providers)
    bundle = _build_extractor(
        extractor,
        parser_names=parser_names,
        allow_live=allow_live,
        fixtures_path=fixtures_path,
    )
    validation_engine: ValidationEngine = build_default_engine()

    # Per-parser aggregate state.
    latencies: dict[str, list[int]] = {name: [] for name in parser_names}
    errors_by_class: dict[str, dict[ErrorClass, int]] = {
        name: dict.fromkeys(ERROR_CLASSES, 0) for name in parser_names
    }
    error_cases: dict[str, int] = dict.fromkeys(parser_names, 0)
    evidence_totals: dict[str, dict[str, int]] = {
        name: {"total": 0, "page_match": 0, "found_anywhere": 0} for name in parser_names
    }
    layout_totals: dict[str, dict[str, int]] = {
        name: {"pages": 0, "items": 0, "items_with_bbox": 0} for name in parser_names
    }

    # Per-field extraction counters (TP/FP/FN), seeded with every gold field.
    field_counts: dict[str, dict[str, int]] = {}
    # Document-level outcome counters (see the ``document_outcomes``
    # aggregate built after the loop). ``critical_exact_*`` are seeded with
    # every gold field so a field with no eligible case reports null, not
    # an absent key.
    critical_exact_eligible: dict[str, int] = {}
    critical_exact_matches: dict[str, int] = {}
    for case in selected_cases:
        for field_name in case.gold.critical:
            field_counts.setdefault(field_name, {"tp": 0, "fp": 0, "fn": 0})
            critical_exact_eligible.setdefault(field_name, 0)
            critical_exact_matches.setdefault(field_name, 0)

    cases_out: list[dict[str, Any]] = []
    cases_with_extraction = 0
    intervention_count = 0
    all_critical_correct_count = 0
    blocked_by_validation_count = 0
    simulated_approved_count = 0
    extraction_cost_total = Decimal("0")
    extraction_cost_reported = False
    per_case_processing_ms: list[int] = []

    for case in selected_cases:
        stages: dict[str, dict[str, Any]] = {}

        # --- ingest ------------------------------------------------------
        started = time.perf_counter()
        ingest_error: str | None = None
        content = b""
        mime_type = "application/octet-stream"
        try:
            content = case.path.read_bytes()
        except OSError as exc:
            ingest_error = _error_text(exc)
        ingest_latency = int((time.perf_counter() - started) * 1000)
        if ingest_error is not None:
            stages["ingest"] = StageRecord(
                stage="ingest",
                status="error",
                transformation_version="dief-ingest/v1 (magic-byte sniff)",
                latency_ms=ingest_latency,
                error_class="unknown",
                error=ingest_error,
                metrics={"file": case.file},
            ).to_dict()
        else:
            mime_type = infer_mime_type(filename=case.file, content=content)
            stages["ingest"] = StageRecord(
                stage="ingest",
                status="ok",
                output_sha256=case.sha256,
                transformation_version="dief-ingest/v1 (magic-byte sniff)",
                latency_ms=ingest_latency,
                metrics={
                    "file": case.file,
                    "size_bytes": len(content),
                    "mime_type": mime_type,
                    "sha256_verified": _sha256_bytes(content) == case.sha256,
                },
            ).to_dict()

        # --- parse / ocr / layout / normalization / evidence per parser --
        parse_failed: list[str] = []
        for spec in specs:
            name = spec.name
            parse_stage = f"parse:{name}"
            ocr_stage = f"ocr:{name}"
            layout_stage = f"layout:{name}"
            normalization_stage = f"normalization:{name}"
            evidence_stage = f"evidence:{name}"

            if ingest_error is not None:
                reason = f"ingest failed: {ingest_error}"
                for stage_name in (
                    parse_stage,
                    ocr_stage,
                    layout_stage,
                    normalization_stage,
                    evidence_stage,
                ):
                    stages[stage_name] = _skipped(
                        stage_name,
                        reason=reason,
                        transformation_version=spec.transformation_version,
                    ).to_dict()
                parse_failed.append(name)
                continue

            adapter_started = time.perf_counter()
            result: OCRResult | None = None
            adapter_error: Exception | None = None
            try:
                result = spec.provider.extract_text(content=content, mime_type=mime_type)
            except Exception as exc:  # recorded per-case, never raised
                adapter_error = exc
            adapter_latency = int((time.perf_counter() - adapter_started) * 1000)
            latencies[name].append(adapter_latency)

            if adapter_error is not None or result is None:
                error_class = _error_class(adapter_error) if adapter_error else "unknown"
                error_text = (
                    _error_text(adapter_error) if adapter_error else "parser returned no result"
                )
                errors_by_class[name][error_class] += 1
                error_cases[name] += 1
                parse_failed.append(name)
                stages[parse_stage] = StageRecord(
                    stage=parse_stage,
                    status="error",
                    input_sha256=case.sha256,
                    transformation_version=spec.transformation_version,
                    latency_ms=adapter_latency,
                    error_class=error_class,
                    error=error_text,
                    metrics={"parser": name, "mime_type": mime_type},
                ).to_dict()
                skip_reason = f"parse/ocr failed for parser {name}: {error_text}"
                for stage_name in (ocr_stage, layout_stage, normalization_stage, evidence_stage):
                    stages[stage_name] = _skipped(
                        stage_name,
                        reason=skip_reason,
                        input_sha256=case.sha256,
                        transformation_version=spec.transformation_version,
                    ).to_dict()
                continue

            transformation = _result_transformation_version(spec, result)
            if result.output_sha256:
                output_sha = result.output_sha256
                output_sha_source = "parser"
            else:
                output_sha = _canonical_pages_sha(result)
                output_sha_source = "dief-canonical"
            item_count = sum(len(page.items or ()) for page in result.pages)
            items_with_bbox = sum(
                1
                for page in result.pages
                for item in (page.items or ())
                if item.width > 0 and item.height > 0
            )
            items_with_confidence = sum(
                1
                for page in result.pages
                for item in (page.items or ())
                if item.confidence is not None
            )
            char_count = sum(len(page.text) for page in result.pages)
            stages[parse_stage] = StageRecord(
                stage=parse_stage,
                status="ok",
                input_sha256=case.sha256,
                output_sha256=output_sha,
                transformation_version=transformation,
                latency_ms=adapter_latency,
                metrics={
                    "parser": name,
                    "mime_type": mime_type,
                    "page_count": len(result.pages),
                    "output_sha256_source": output_sha_source,
                },
            ).to_dict()
            stages[ocr_stage] = StageRecord(
                stage=ocr_stage,
                status="ok",
                input_sha256=output_sha,
                output_sha256=output_sha,
                transformation_version=transformation,
                latency_ms=adapter_latency,
                metrics={
                    "parser": name,
                    "page_count": len(result.pages),
                    "char_count": char_count,
                    "item_count": item_count,
                    "items_with_bbox": items_with_bbox,
                    "items_with_confidence": items_with_confidence,
                    "language": result.language,
                    "output_sha256_source": output_sha_source,
                },
            ).to_dict()

            layout_started = time.perf_counter()
            layout_payload = [
                {
                    "page": page.page_number,
                    "items": [
                        [
                            item.text,
                            round(item.x, 2),
                            round(item.y, 2),
                            round(item.width, 2),
                            round(item.height, 2),
                        ]
                        for item in (page.items or ())
                    ],
                }
                for page in result.pages
            ]
            layout_sha = _sha256_json(layout_payload)
            layout_latency = int((time.perf_counter() - layout_started) * 1000)
            stages[layout_stage] = StageRecord(
                stage=layout_stage,
                status="ok",
                input_sha256=output_sha,
                output_sha256=layout_sha,
                transformation_version=transformation,
                latency_ms=layout_latency,
                metrics={
                    "page_count": len(result.pages),
                    "item_count": item_count,
                    "items_with_bbox": items_with_bbox,
                    "items_with_confidence": items_with_confidence,
                },
            ).to_dict()
            layout_totals[name]["pages"] += len(result.pages)
            layout_totals[name]["items"] += item_count
            layout_totals[name]["items_with_bbox"] += items_with_bbox

            norm_started = time.perf_counter()
            normalized_by_page: dict[int, str] = {
                page.page_number: _normalize_text(page.text) for page in result.pages
            }
            normalized_texts = [normalized_by_page[page.page_number] for page in result.pages]
            normalization_sha = _sha256_json(normalized_texts)
            normalization_latency = int((time.perf_counter() - norm_started) * 1000)
            stages[normalization_stage] = StageRecord(
                stage=normalization_stage,
                status="ok",
                input_sha256=layout_sha,
                output_sha256=normalization_sha,
                transformation_version="whitespace-casefold/v1",
                latency_ms=normalization_latency,
                metrics={
                    "page_count": len(result.pages),
                    "normalized_char_count": sum(len(t) for t in normalized_texts),
                },
            ).to_dict()

            ev_started = time.perf_counter()
            joined = " ".join(normalized_texts)
            evidence_items: list[dict[str, Any]] = []
            page_match_count = 0
            found_anywhere_count = 0
            for expectation in case.gold.evidence:
                needle = _normalize_text(expectation.source_text)
                page_text = normalized_by_page.get(expectation.page, "")
                page_match = bool(needle) and needle in page_text
                found_anywhere = bool(needle) and needle in joined
                if page_match:
                    page_match_count += 1
                if found_anywhere:
                    found_anywhere_count += 1
                evidence_items.append(
                    {
                        "field": expectation.field,
                        "page": expectation.page,
                        "page_match": page_match,
                        "found_anywhere": found_anywhere,
                    }
                )
            evidence_total = len(evidence_items)
            evidence_metrics: dict[str, Any] = {
                "evidence_total": evidence_total,
                "page_match_count": page_match_count,
                "found_anywhere_count": found_anywhere_count,
                "page_match_rate": (page_match_count / evidence_total) if evidence_total else None,
                "found_anywhere_rate": (
                    (found_anywhere_count / evidence_total) if evidence_total else None
                ),
                "items": evidence_items,
            }
            evidence_sha = _sha256_json(
                {
                    "items": evidence_items,
                    "rates": {
                        "page_match_rate": evidence_metrics["page_match_rate"],
                        "found_anywhere_rate": evidence_metrics["found_anywhere_rate"],
                    },
                }
            )
            stages[evidence_stage] = StageRecord(
                stage=evidence_stage,
                status="ok",
                input_sha256=normalization_sha,
                output_sha256=evidence_sha,
                transformation_version="evidence-containment/v1 (whitespace+casefold)",
                latency_ms=int((time.perf_counter() - ev_started) * 1000),
                metrics=evidence_metrics,
            ).to_dict()
            evidence_totals[name]["total"] += evidence_total
            evidence_totals[name]["page_match"] += page_match_count
            evidence_totals[name]["found_anywhere"] += found_anywhere_count

        # --- extraction ---------------------------------------------------
        extraction_present = False
        extraction_obj: EvidencedInvoiceExtraction | None = None
        predicted_type: DocumentType | None = None
        critical_matches: dict[str, bool] = {}
        critical_mismatches: list[str] = []

        if ingest_error is not None:
            stages["extraction"] = _skipped(
                "extraction",
                reason=f"ingest failed: {ingest_error}",
                transformation_version=bundle.transformation_version,
            ).to_dict()
        elif bundle.build_error is not None:
            stages["extraction"] = StageRecord(
                stage="extraction",
                status="error",
                input_sha256=case.sha256,
                transformation_version=bundle.transformation_version,
                error_class=bundle.build_error_class or "config",
                error=bundle.build_error,
                metrics={"extractor": extractor},
            ).to_dict()
        elif bundle.extractor is None:
            stages["extraction"] = _skipped(
                "extraction",
                reason=bundle.unavailable_reason or "not requested",
                input_sha256=case.sha256,
                transformation_version=bundle.transformation_version,
                extra_metrics={"available": False, "extractor": extractor},
            ).to_dict()
        elif (
            isinstance(bundle.extractor, StubExtractor)
            and case.sha256 not in bundle.extractor._fixtures
        ):
            stages["extraction"] = StageRecord(
                stage="extraction",
                status="unavailable",
                input_sha256=case.sha256,
                transformation_version=bundle.transformation_version,
                metrics={
                    "available": False,
                    "extractor": extractor,
                    "reason": f"no stub fixture for content sha256 {case.sha256}",
                },
            ).to_dict()
        else:
            ex_started = time.perf_counter()
            ex_error: Exception | None = None
            ex_output: Any = None
            try:
                classification = bundle.extractor.classify(
                    filename=case.file, mime_type=mime_type, content=content
                )
                predicted_type = classification.document_type
                ex_output = bundle.extractor.extract(
                    document_type=classification.document_type,
                    filename=case.file,
                    content=content,
                )
            except Exception as exc:  # recorded per-case, never raised
                ex_error = exc
            ex_latency = int((time.perf_counter() - ex_started) * 1000)

            if ex_error is not None or ex_output is None:
                if (
                    extractor == "stub"
                    and ex_error is not None
                    and "no stub fixture" in str(ex_error)
                ):
                    stages["extraction"] = StageRecord(
                        stage="extraction",
                        status="unavailable",
                        input_sha256=case.sha256,
                        transformation_version=bundle.transformation_version,
                        latency_ms=ex_latency,
                        metrics={
                            "available": False,
                            "extractor": extractor,
                            "reason": f"no stub fixture for content sha256 {case.sha256}",
                        },
                    ).to_dict()
                else:
                    err_cost = getattr(ex_error, "cost_usd", None) if ex_error else None
                    err_cost_str: str | None = None
                    if isinstance(err_cost, (Decimal, int, float)) and not isinstance(
                        err_cost, bool
                    ):
                        extraction_cost_total += Decimal(str(err_cost))
                        extraction_cost_reported = True
                        err_cost_str = str(err_cost)
                    stages["extraction"] = StageRecord(
                        stage="extraction",
                        status="error",
                        input_sha256=case.sha256,
                        transformation_version=bundle.transformation_version,
                        latency_ms=ex_latency,
                        error_class=_error_class(ex_error) if ex_error else "unknown",
                        error=_error_text(ex_error) if ex_error else "extractor returned no output",
                        metrics={
                            "extractor": extractor,
                            "available": False,
                            "cost_usd": err_cost_str,
                        },
                    ).to_dict()
            else:
                extraction_present = True
                cases_with_extraction += 1
                extraction_obj = cast(EvidencedInvoiceExtraction, ex_output.extraction)
                predicted_map = _predicted_canonical_map(extraction_obj)
                predicted_present = {
                    field_name
                    for field_name, canonical in predicted_map.items()
                    if canonical is not None and field_name != "currency"
                }
                universe = sorted(set(case.gold.critical) | predicted_present)
                for field_name in universe:
                    counters = field_counts.setdefault(field_name, {"tp": 0, "fp": 0, "fn": 0})
                    gold_present = field_name in case.gold.critical
                    pred_present = field_name in predicted_present
                    predicted_value = getattr(
                        getattr(extraction_obj, field_name, None), "value", None
                    )
                    if gold_present:
                        gold_canonical = _canonical_gold(
                            field_name, case.gold.critical[field_name], predicted_value
                        )
                        correct = pred_present and predicted_map.get(field_name) == gold_canonical
                        critical_matches[field_name] = bool(correct)
                        # Eligible for exact-match: extraction present (we are
                        # in the success branch) and gold exists for the field.
                        critical_exact_eligible[field_name] += 1
                        if correct:
                            critical_exact_matches[field_name] += 1
                        if not correct:
                            critical_mismatches.append(field_name)
                    else:
                        correct = False
                    if correct:
                        counters["tp"] += 1
                    else:
                        if pred_present:
                            counters["fp"] += 1
                        if gold_present:
                            counters["fn"] += 1
                metadata = ex_output.metadata
                if metadata.model_name:
                    ex_transformation = f"{metadata.provider}/{metadata.model_name}"
                else:
                    ex_transformation = bundle.transformation_version
                output_latency = ex_output.latency_ms
                reported_cost: Decimal | None = ex_output.cost_usd
                if reported_cost is not None:
                    extraction_cost_total += reported_cost
                    extraction_cost_reported = True
                stages["extraction"] = StageRecord(
                    stage="extraction",
                    status="ok",
                    input_sha256=case.sha256,
                    output_sha256=_sha256_bytes(extraction_obj.model_dump_json().encode("utf-8")),
                    transformation_version=ex_transformation,
                    latency_ms=output_latency if output_latency is not None else ex_latency,
                    metrics={
                        "available": True,
                        "extractor": extractor,
                        "document_type": (
                            predicted_type.value if predicted_type is not None else None
                        ),
                        "confidence": str(ex_output.confidence),
                        "cost_usd": (
                            str(ex_output.cost_usd) if ex_output.cost_usd is not None else None
                        ),
                        "served_model": ex_output.served_model,
                        "critical_total": len(case.gold.critical),
                        "critical_matches": sum(1 for ok in critical_matches.values() if ok),
                        "critical": critical_matches,
                        "mismatches": critical_mismatches,
                    },
                ).to_dict()

        # --- validation (pure rules, only with an extraction) -------------
        validation_issues = 0
        validation_failed = False
        validation_ran = False
        validation_passed = False
        validation_output_sha: str | None = None
        if extraction_obj is not None and extraction_present:
            val_started = time.perf_counter()
            try:
                ctx = ValidationContext(
                    extraction=_plain_extraction(extraction_obj),
                    evidenced=extraction_obj,
                    document_type=predicted_type,
                )
                val_result = validation_engine.run(ctx)
            except Exception as exc:  # recorded per-case, never raised
                validation_failed = True
                validation_ran = True
                stages["validation"] = StageRecord(
                    stage="validation",
                    status="error",
                    input_sha256=case.sha256,
                    transformation_version=RULESET_VERSION,
                    latency_ms=int((time.perf_counter() - val_started) * 1000),
                    error_class="unknown",
                    error=_error_text(exc),
                ).to_dict()
            else:
                validation_ran = True
                validation_issues = len(val_result.issues)
                # The engine sets ``passed`` iff there are no issues, so
                # requiring both is equivalent today and fail-closed if a
                # future ruleset ever separates the two.
                validation_passed = bool(val_result.passed) and validation_issues == 0
                validation_output_sha = _sha256_bytes(val_result.model_dump_json().encode())
                stages["validation"] = StageRecord(
                    stage="validation",
                    status="ok",
                    input_sha256=case.sha256,
                    output_sha256=validation_output_sha,
                    transformation_version=val_result.ruleset_version,
                    latency_ms=int((time.perf_counter() - val_started) * 1000),
                    metrics={
                        "issues_count": validation_issues,
                        "passed": val_result.passed,
                        "issue_codes": [issue.code for issue in val_result.issues],
                        "ruleset_version": val_result.ruleset_version,
                    },
                ).to_dict()
        else:
            stages["validation"] = _skipped(
                "validation",
                reason="extraction unavailable",
                input_sha256=case.sha256,
                transformation_version=RULESET_VERSION,
            ).to_dict()

        # --- document-level outcome (derived from the records above) -------
        # All-critical-correct requires an extraction and every gold critical
        # field matching (``critical_mismatches`` is empty only then; with no
        # gold critical fields it is vacuously true for an extracted case).
        # Blocked by validation means the stage ran (ok or error) and did not
        # pass. Simulated approval additionally requires validation to have
        # passed; no approval/export is executed by DIEF (see docstring).
        all_critical_correct = extraction_present and not critical_mismatches
        if all_critical_correct:
            all_critical_correct_count += 1
        if validation_ran and not validation_passed:
            blocked_by_validation_count += 1
        if all_critical_correct and validation_passed:
            simulated_approved_count += 1

        # --- human intervention (derived, never executed) -----------------
        reasons: list[str] = []
        if not extraction_present:
            reasons.append("extraction unavailable")
        if critical_mismatches:
            reasons.append("critical field mismatch: " + ", ".join(critical_mismatches))
        if validation_issues > 0:
            reasons.append(f"validation issues: {validation_issues}")
        if validation_failed:
            reasons.append("validation failed to run")
        if parse_failed:
            reasons.append("parse/ocr error for parser(s): " + ", ".join(sorted(parse_failed)))
        intervention_required = bool(reasons)
        if intervention_required:
            intervention_count += 1
        stages["human_intervention"] = StageRecord(
            stage="human_intervention",
            status="ok",
            input_sha256=validation_output_sha or case.sha256,
            output_sha256=_sha256_json({"required": intervention_required, "reasons": reasons}),
            transformation_version="dief-human-intervention/v1 (derived)",
            metrics={"required": intervention_required, "reasons": reasons},
        ).to_dict()
        per_case_processing_ms.append(_case_processing_ms(stages))

        cases_out.append(
            {
                "id": case.id,
                "file": case.file,
                "sha256": case.sha256,
                "source_kind": case.source_kind.value,
                "split": case.split,
                "stages": stages,
            }
        )

    close = getattr(bundle.extractor, "close", None) if bundle.extractor else None
    if callable(close):
        close()

    per_parser: dict[str, Any] = {}
    for name in parser_names:
        ev = evidence_totals[name]
        ev_total = ev["total"]
        per_parser[name] = {
            "cases": len(cases_out),
            "error_cases": error_cases[name],
            "errors_by_class": dict(errors_by_class[name]),
            "evidence": {
                "total": ev_total,
                "page_match": ev["page_match"],
                "found_anywhere": ev["found_anywhere"],
                "page_match_rate": (ev["page_match"] / ev_total) if ev_total else None,
                "found_anywhere_rate": ((ev["found_anywhere"] / ev_total) if ev_total else None),
            },
            "pages_total": layout_totals[name]["pages"],
            "items_total": layout_totals[name]["items"],
            "items_with_bbox_total": layout_totals[name]["items_with_bbox"],
            "latency_p50": _percentile(latencies[name], 50),
            "latency_p95": _percentile(latencies[name], 95),
            "latency_ms": {
                "p50": _percentile(latencies[name], 50),
                "p95": _percentile(latencies[name], 95),
            },
        }

    per_field: dict[str, Any] = {}
    for field_name in sorted(field_counts):
        counters = field_counts[field_name]
        precision, recall, f1 = _prf(counters["tp"], counters["fp"], counters["fn"])
        per_field[field_name] = {
            "tp": counters["tp"],
            "fp": counters["fp"],
            "fn": counters["fn"],
            "precision": precision,
            "recall": recall,
            "f1": f1,
        }

    total_cases = len(cases_out)
    intervention_rate: float | None = (intervention_count / total_cases) if total_cases else None
    median_processing_ms = _percentile(per_case_processing_ms, 50)
    p95_processing_ms = _percentile(per_case_processing_ms, 95)
    cost_per_approved_document_usd: str | None = (
        str(extraction_cost_total / simulated_approved_count)
        if simulated_approved_count and extraction_cost_reported
        else None
    )
    # ``*_pct`` keys are fractions in [0, 1] (see ``_fraction``); denominators
    # are ``cases_total`` except per-field exact-match (eligible cases).
    # ``simulated_*`` are SIMULATED — no approval/export runs in DIEF; export
    # would be deterministic from the approved snapshot, so both keys count
    # the same simulated-approved set.
    document_outcomes: dict[str, Any] = {
        "cases_total": total_cases,
        "all_critical_correct_pct": _fraction(all_critical_correct_count, total_cases),
        "requiring_human_correction_pct": intervention_rate,
        "blocked_by_validation_pct": _fraction(blocked_by_validation_count, total_cases),
        "simulated_approved_pct": _fraction(simulated_approved_count, total_cases),
        "simulated_approved_and_exported_pct": _fraction(simulated_approved_count, total_cases),
        "median_processing_seconds": (
            (median_processing_ms / 1000) if median_processing_ms is not None else None
        ),
        "p95_processing_seconds": (p95_processing_ms / 1000)
        if p95_processing_ms is not None
        else None,
        "cost_per_approved_document_usd": cost_per_approved_document_usd,
        "critical_field_exact_match": {
            field_name: ((critical_exact_matches[field_name] / eligible) if eligible else None)
            for field_name, eligible in sorted(critical_exact_eligible.items())
        },
        # Approval/export here are SIMULATED dispositions derived from
        # extraction+validation+gold agreement -- never actual approvals.
        "approved_metric_kind": "simulated",
        "cases_total_n": total_cases,
        "all_critical_correct_ci95": _wilson_interval(all_critical_correct_count, total_cases),
        "requiring_human_correction_ci95": _wilson_interval(intervention_count, total_cases),
        "blocked_by_validation_ci95": _wilson_interval(blocked_by_validation_count, total_cases),
        "simulated_approved_ci95": _wilson_interval(simulated_approved_count, total_cases),
        "simulated_approved_and_exported_ci95": _wilson_interval(
            simulated_approved_count, total_cases
        ),
        "critical_field_eligible_cases": dict(sorted(critical_exact_eligible.items())),
        "critical_field_exact_match_ci95": {
            field_name: _wilson_interval(critical_exact_matches[field_name], eligible)
            for field_name, eligible in sorted(critical_exact_eligible.items())
        },
    }
    # Corpus independence composition (over the SELECTED cases): a corpus
    # dominated by one supplier/template or containing duplicate payloads
    # cannot support generalization claims regardless of field scores.
    from collections import Counter

    _sha_counts = Counter(c.sha256 for c in selected_cases)
    _supplier_counts = Counter(
        name
        for c in selected_cases
        if (name := (c.gold.critical.get("supplier_name") or "").strip().casefold())
    )
    _top_supplier, _top_supplier_n = (
        _supplier_counts.most_common(1)[0] if _supplier_counts else (None, 0)
    )
    corpus_composition: dict[str, Any] = {
        "cases_total": len(selected_cases),
        "by_source_kind": dict(Counter(c.source_kind.value for c in selected_cases)),
        "by_split": {
            "dev": sum(1 for c in selected_cases if c.split == "dev"),
            "heldout": sum(1 for c in selected_cases if c.split == "heldout"),
            "unsplit": sum(1 for c in selected_cases if c.split is None),
        },
        "distinct_sha256": len(_sha_counts),
        "duplicate_sha256_groups": sum(1 for n in _sha_counts.values() if n > 1),
        "distinct_suppliers": len(_supplier_counts),
        "top_supplier": _top_supplier,
        "top_supplier_share": (_top_supplier_n / len(selected_cases)) if selected_cases else None,
        "dominated_by_single_supplier": bool(
            len(selected_cases) >= 10 and _top_supplier_n / max(len(selected_cases), 1) > 0.5
        ),
        "distinct_document_types": len(
            {c.gold.document_type for c in selected_cases if c.gold.document_type}
        ),
        "corpus_manifest_sha256": manifest_sha256,
    }
    aggregates: dict[str, Any] = {
        "cases_total": total_cases,
        "per_parser": per_parser,
        "extraction": {
            "mode": extractor,
            "cases_with_extraction": cases_with_extraction,
            "cases_total": total_cases,
            "per_field": per_field,
        },
        "intervention_required_cases": intervention_count,
        "intervention_rate": intervention_rate,
        "intervention_rate_ci95": _wilson_interval(intervention_count, total_cases),
        "document_outcomes": document_outcomes,
        "corpus_composition": corpus_composition,
    }

    return {
        "framework_version": FRAMEWORK_VERSION,
        "corpus_version": corpus.version,
        "corpus_has_real_documents": corpus.corpus_has_real_documents,
        "corpus_manifest_sha256": manifest_sha256,
        "split": split,
        "parsers": list(parser_names),
        "extractor": extractor,
        "cases": cases_out,
        "aggregates": aggregates,
    }


def build_report(
    corpus_dir: str | Path,
    *,
    parsers: str | Sequence[str] = ("tesseract",),
    extractor: ExtractorMode = "none",
    allow_live: bool = False,
    fixtures_path: str | Path | None = None,
    providers: Mapping[str, OCRProvider] | None = None,
    split: str | None = None,
) -> dict[str, Any]:
    """Alias of :func:`run_corpus` (reads better at call sites)."""
    return run_corpus(
        corpus_dir,
        parsers=parsers,
        extractor=extractor,
        allow_live=allow_live,
        fixtures_path=fixtures_path,
        providers=providers,
        split=split,
    )


evaluate_corpus = run_corpus


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 when a report was produced, 2 on failure."""
    parser = argparse.ArgumentParser(
        prog="python -m evals.dief.run",
        description="Run DIEF over a corpus directory and write a JSON report.",
    )
    parser.add_argument("--corpus", required=True, help="corpus directory")
    parser.add_argument(
        "--parsers",
        default="tesseract",
        help="comma-separated parser names: tesseract[,liteparse] (default tesseract)",
    )
    parser.add_argument(
        "--extractor",
        choices=list(_EXTRACTOR_MODES),
        default="none",
        help="extraction stage mode (default none)",
    )
    parser.add_argument(
        "--allow-live",
        action="store_true",
        help="authorise live OpenRouter calls (also requires OPENROUTER_API_KEY)",
    )
    parser.add_argument(
        "--fixtures",
        default=None,
        help="stub fixtures JSON file (only with --extractor stub)",
    )
    parser.add_argument(
        "--split",
        choices=["dev", "heldout"],
        default=None,
        help="evaluate only cases in this corpus split (dev=tuning, heldout=frozen evaluation)",
    )
    parser.add_argument("--output", default=None, help="also write the report here")
    args = parser.parse_args(argv)

    try:
        report = run_corpus(
            str(args.corpus),
            parsers=parse_parser_names(str(args.parsers)),
            extractor=cast(ExtractorMode, str(args.extractor)),
            allow_live=bool(args.allow_live),
            fixtures_path=str(args.fixtures) if args.fixtures else None,
            split=str(args.split) if args.split else None,
        )
    except CorpusError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2
    except (OSError, ProviderError, RuntimeError, ValueError) as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2

    rendered = json.dumps(report, indent=2)
    if args.output is not None:
        try:
            Path(str(args.output)).write_text(rendered + "\n", encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"error: cannot write report to {args.output}: {exc}\n")
            return 2
    sys.stdout.write(rendered + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
