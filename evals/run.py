"""Evaluation runner CLI (T-2.6): score a gold dataset against stub fixtures.

Usage::

    uv run python -m evals.run --dataset gold-v1 [--output report.json]

Resolves ``evals/datasets/{name}.json`` plus ``{name}.fixtures.json``
relative to this file, builds a :class:`StubExtractor` from the fixtures,
and prints the JSON report to stdout (also written to ``--output`` when
given). Exit code 0 means a report was produced; 2 means the dataset or
fixtures could not be loaded.

Stub adapter: gold cases store no raw bytes, only the content SHA-256 that
keys the stub fixtures, so the byte-keyed ``classify``/``extract`` entry
points cannot be called directly. :func:`_predict` therefore replicates
the stub's classify/extract logic over the fixture for the case's digest
(document type + confidence, then ``extraction_json`` validation). Two
dimensions are scored independently, mirroring the real pipeline:

* Classification is gated exactly like the backend: a fixture type that
  :func:`classify_outcome` maps to ``REVIEW_REQUIRED`` (auto-processable
  type below the 0.80 confidence threshold) has effective predicted type
  ``UNKNOWN`` for scoring, so it counts as missed. Unsupported types keep
  their raw predicted type.
* Extraction fields are still scored against the parsed fixture
  extraction (the pipeline would park a low-confidence document for
  review without extracting). The gold eval thus measures stub/fixture
  fidelity on both axes; real-provider evals come after Gate V.
"""

import argparse
import json
import sys
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any

from contracts.extraction.models import DocumentType, EvidencedInvoiceExtraction
from pydantic import ValidationError

from backend.domain.documents.classification import classify_outcome
from backend.infrastructure.ai.protocols import (
    ClassificationResult,
    ProviderOutputError,
)
from backend.infrastructure.ai.stub import StubExtractor, load_stub_extractor
from evals.dataset import DatasetError, load_dataset_document
from evals.metrics import CaseResult, aggregate, score_case

__all__ = ["main", "run_dataset"]

DATASETS_DIR: Path = Path(__file__).resolve().parent / "datasets"
"""Default directory holding ``{name}.json`` / ``{name}.fixtures.json`` pairs."""


@dataclass(frozen=True)
class _Prediction:
    predicted_type: DocumentType
    extraction: EvidencedInvoiceExtraction | None
    error: str | None
    raw_document_type: DocumentType | None
    confidence: Decimal | None


def _fixture_confidence(fixture: dict[str, Any]) -> Decimal:
    raw = fixture.get("confidence")
    if raw is None:
        return Decimal("0")
    return Decimal(str(raw))


def _predict(extractor: StubExtractor, sha256: str) -> _Prediction:
    """Replicate stub classify+extract for a fixture keyed by content sha256."""
    # Stub-internals adapter: fixtures are keyed by content sha256 directly.
    fixture = extractor._fixtures.get(sha256)
    if fixture is None:
        return _Prediction(DocumentType.UNKNOWN, None, None, None, None)
    if fixture.get("malformed"):
        return _Prediction(
            DocumentType.UNKNOWN,
            None,
            "stub fixture is marked malformed",
            None,
            None,
        )

    raw_type_value = fixture.get("document_type")
    if raw_type_value is None:
        raw_type: DocumentType | None = None
        confidence = Decimal("0")
    else:
        try:
            raw_type = DocumentType(str(raw_type_value))
        except ValueError:
            return _Prediction(
                DocumentType.UNKNOWN,
                None,
                f"stub fixture has unknown document_type {raw_type_value!r}",
                None,
                None,
            )
        try:
            confidence = _fixture_confidence(fixture)
        except InvalidOperation:
            return _Prediction(
                DocumentType.UNKNOWN,
                None,
                f"stub fixture confidence {fixture.get('confidence')!r} is not a decimal number",
                raw_type,
                None,
            )

    if raw_type is None:
        effective_type = DocumentType.UNKNOWN
    else:
        outcome = classify_outcome(ClassificationResult(raw_type, confidence))
        effective_type = DocumentType.UNKNOWN if outcome == "REVIEW_REQUIRED" else raw_type

    raw_json = fixture.get("extraction_json")
    if not isinstance(raw_json, str):
        return _Prediction(
            effective_type,
            None,
            "stub fixture is missing extraction_json (raw JSON string)",
            raw_type,
            confidence,
        )
    try:
        extraction = EvidencedInvoiceExtraction.model_validate_json(raw_json)
    except ValidationError as exc:
        return _Prediction(
            effective_type,
            None,
            f"stub extraction_json failed schema validation: {exc}",
            raw_type,
            confidence,
        )
    return _Prediction(effective_type, extraction, None, raw_type, confidence)


def run_dataset(dataset_name: str, *, datasets_dir: Path | None = None) -> dict[str, Any]:
    """Score ``{dataset_name}`` against its stub fixtures; return the report dict."""
    base = datasets_dir if datasets_dir is not None else DATASETS_DIR
    dataset = load_dataset_document(base / f"{dataset_name}.json")
    extractor = load_stub_extractor(base / f"{dataset_name}.fixtures.json")

    results: list[CaseResult] = []
    for case in dataset.cases:
        prediction = _predict(extractor, case.content_sha256)
        results.append(
            score_case(
                case,
                prediction.extraction,
                prediction.predicted_type,
                prediction_error=prediction.error,
            )
        )

    report: dict[str, Any] = {
        "dataset": dataset.name,
        "version": dataset.version,
    }
    report.update(aggregate(results))
    report["case_results"] = [result.to_dict() for result in results]
    return report


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 when a report was produced, 2 on load errors."""
    parser = argparse.ArgumentParser(
        prog="python -m evals.run",
        description="Score a gold dataset against its stub fixtures.",
    )
    parser.add_argument(
        "--dataset",
        required=True,
        help="dataset name under evals/datasets/ (e.g. gold-v1)",
    )
    parser.add_argument(
        "--output",
        default=None,
        help="also write the JSON report to this path",
    )
    args = parser.parse_args(argv)

    try:
        report = run_dataset(str(args.dataset))
    except (DatasetError, OSError, ProviderOutputError, ValueError) as exc:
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
