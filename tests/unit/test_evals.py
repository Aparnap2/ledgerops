"""Evaluation harness (T-2.6): loader, metrics, and gold-v1 CLI.

All aggregate expectations below are hand-computed from the metric
definitions in ``evals/README.md`` — never derived from the code under test.
"""

import base64
import copy
import hashlib
import json
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

import pytest
from contracts.extraction.models import (
    DocumentType,
    EvidencedInvoiceExtraction,
    ExtractionMetadata,
    FieldEvidence,
    InvoiceLine,
    Money,
)
from evals.dataset import DatasetError, GoldCase, load_dataset
from evals.metrics import CaseResult, aggregate, compare_field, is_valid_gstin, score_case
from evals.run import main, run_dataset

from backend.infrastructure.ai.protocols import (
    ClassificationResult,
    ExtractionOutput,
    ProviderOutputError,
)

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
GOLD_V1_PATH = REPO_ROOT / "evals" / "datasets" / "gold-v1.json"


def _evidence(value: Any, *, page: int | None = 1) -> FieldEvidence[Any]:
    return FieldEvidence(value=value, page=page)


def _case(
    case_id: str,
    expected_type: DocumentType,
    expected: EvidencedInvoiceExtraction,
) -> GoldCase:
    return GoldCase(
        id=case_id,
        sha256="0" * 64,
        filename=f"{case_id}.pdf",
        mime_type="application/pdf",
        expected_document_type=expected_type,
        expected=expected,
    )


# ---------------------------------------------------------------------------
# Loader
# ---------------------------------------------------------------------------


def _base_payload() -> dict[str, Any]:
    return {
        "name": "tiny",
        "version": 1,
        "cases": [
            {
                "id": "c1",
                "sha256": "0" * 64,
                "filename": "a.pdf",
                "mime_type": "application/pdf",
                "expected_document_type": "PURCHASE_INVOICE",
                "expected": {
                    "supplier_name": {"value": "Acme", "page": 1},
                },
            }
        ],
    }


def _write_dataset(tmp_path: Path, payload: dict[str, Any]) -> Path:
    path = tmp_path / "dataset.json"
    path.write_text(json.dumps(payload), encoding="utf-8")
    return path


def test_loader_accepts_valid_dataset(tmp_path: Path) -> None:
    cases = load_dataset(_write_dataset(tmp_path, _base_payload()))
    assert len(cases) == 1
    case = cases[0]
    assert case.id == "c1"
    assert case.content_sha256 == "0" * 64
    assert case.expected_document_type is DocumentType.PURCHASE_INVOICE
    assert case.expected.supplier_name.value == "Acme"


def test_loader_rejects_unknown_top_level_key(tmp_path: Path) -> None:
    payload = _base_payload()
    payload["unexpected"] = 1
    with pytest.raises(DatasetError, match="unknown keys"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_rejects_unknown_case_key(tmp_path: Path) -> None:
    payload = _base_payload()
    payload["cases"][0]["unexpected"] = 1
    with pytest.raises(DatasetError, match="unknown keys"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_rejects_missing_case_field(tmp_path: Path) -> None:
    payload = _base_payload()
    del payload["cases"][0]["filename"]
    with pytest.raises(DatasetError, match="missing required keys"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_rejects_missing_top_level_cases(tmp_path: Path) -> None:
    payload = _base_payload()
    del payload["cases"]
    with pytest.raises(DatasetError, match="missing required keys"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_rejects_unknown_key_inside_expected(tmp_path: Path) -> None:
    payload = _base_payload()
    payload["cases"][0]["expected"]["unexpected"] = {}
    with pytest.raises(DatasetError, match="invalid expected extraction"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_rejects_unknown_document_type(tmp_path: Path) -> None:
    payload = _base_payload()
    payload["cases"][0]["expected_document_type"] = "INVOICE-ish"
    with pytest.raises(DatasetError, match="unknown expected_document_type"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_rejects_malformed_sha256(tmp_path: Path) -> None:
    payload = _base_payload()
    payload["cases"][0]["sha256"] = "XYZ"
    with pytest.raises(DatasetError, match="sha256 must be 64 lowercase hex"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_accepts_content_base64_matching_sha(tmp_path: Path) -> None:
    payload = _base_payload()
    raw = b"hello-gold-bytes"
    payload["cases"][0]["sha256"] = hashlib.sha256(raw).hexdigest()
    payload["cases"][0]["content_base64"] = base64.b64encode(raw).decode("ascii")
    cases = load_dataset(_write_dataset(tmp_path, payload))
    assert cases[0].content == raw
    assert cases[0].content_base64 == base64.b64encode(raw).decode("ascii")


def test_loader_rejects_content_base64_sha_mismatch(tmp_path: Path) -> None:
    payload = _base_payload()
    payload["cases"][0]["content_base64"] = base64.b64encode(b"other bytes").decode("ascii")
    with pytest.raises(DatasetError, match="content_base64 sha256 does not match"):
        load_dataset(_write_dataset(tmp_path, payload))


def test_loader_rejects_duplicate_case_id(tmp_path: Path) -> None:
    payload = _base_payload()
    second = copy.deepcopy(payload["cases"][0])
    second["sha256"] = "1" * 64
    payload["cases"].append(second)
    with pytest.raises(DatasetError, match="duplicate case id"):
        load_dataset(_write_dataset(tmp_path, payload))


# ---------------------------------------------------------------------------
# compare_field / GSTIN
# ---------------------------------------------------------------------------


def test_compare_field_money_decimal_equality_ignores_trailing_zeros() -> None:
    expected = _evidence(Money(amount=Decimal("118.00"), currency="INR"))
    predicted = _evidence(Money(amount=Decimal("118.0"), currency="INR"))
    assert compare_field(expected, predicted) is True


def test_compare_field_money_amount_mismatch() -> None:
    expected = _evidence(Money(amount="118.00"))
    predicted = _evidence(Money(amount="119.00"))
    assert compare_field(expected, predicted) is False


def test_compare_field_decimal_equality() -> None:
    assert compare_field(_evidence(Decimal("1.50")), _evidence(Decimal("1.5"))) is True
    assert compare_field(_evidence(Decimal("1.50")), _evidence(Decimal("1.51"))) is False


def test_compare_field_date() -> None:
    assert compare_field(_evidence(date(2026, 12, 1)), _evidence(date(2026, 12, 1))) is True
    assert compare_field(_evidence(date(2026, 12, 1)), _evidence(date(2026, 12, 2))) is False


def test_compare_field_string_is_exact() -> None:
    assert compare_field(_evidence("Acme"), _evidence("Acme")) is True
    assert compare_field(_evidence("Acme"), _evidence("acme")) is False


def test_compare_field_none_cases() -> None:
    empty: FieldEvidence[Any] = FieldEvidence()
    present = _evidence("Acme")
    assert compare_field(empty, FieldEvidence[Any]()) is True
    assert compare_field(empty, present) is False
    assert compare_field(present, empty) is False
    # Missing envelopes behave as value=None envelopes.
    assert compare_field(None, None) is True
    assert compare_field(present, None) is False
    assert compare_field(None, present) is False


@pytest.mark.parametrize(
    "gstin",
    ["29ABCDE1234F1Z5", "27AAABC1234C1Z5", "19ABCDE1234F1Z5"],
)
def test_is_valid_gstin_accepts_valid_samples(gstin: str) -> None:
    assert is_valid_gstin(gstin) is True


@pytest.mark.parametrize(
    "gstin",
    [
        "29ABCDE1234F0Z5",  # 13th char must be [1-9A-Z], not 0
        "29abcde1234F1Z5",  # lowercase letters
        "29ABCDE1234F1Z",  # too short
        "9ABCDE1234F1Z5",  # one leading digit
        "UKABCDE1234F1Z5",  # non-digit state code
        "",
    ],
)
def test_is_valid_gstin_rejects_invalid_samples(gstin: str) -> None:
    assert is_valid_gstin(gstin) is False


# ---------------------------------------------------------------------------
# score_case + aggregate (hand-computed)
# ---------------------------------------------------------------------------


def _synthetic_results() -> list[CaseResult]:
    """Three hand-scored cases; expectations are computed in the test below."""
    widget = InvoiceLine(description="Widgets", quantity="10")

    case_a = _case(
        "a",
        DocumentType.PURCHASE_INVOICE,
        EvidencedInvoiceExtraction(
            supplier_name=_evidence("Acme"),
            supplier_gstin=_evidence("29ABCDE1234F1Z5"),
            invoice_number=_evidence("INV-1"),
            invoice_date=_evidence(date(2026, 1, 1), page=2),
            grand_total=_evidence(Money(amount="100.00")),
            lines=[widget],
        ),
    )
    predicted_a = EvidencedInvoiceExtraction(
        supplier_name=_evidence("Acme"),
        supplier_gstin=_evidence("bad"),
        invoice_number=_evidence("INV-1", page=None),
        invoice_date=_evidence(date(2026, 1, 2)),
        grand_total=_evidence(Money(amount="100.0")),
        lines=[InvoiceLine(description="Widgets", quantity="10")],
    )
    result_a = score_case(case_a, predicted_a, DocumentType.PURCHASE_INVOICE)

    case_b = _case("b", DocumentType.UNKNOWN, EvidencedInvoiceExtraction())
    predicted_b = EvidencedInvoiceExtraction(
        supplier_name=_evidence("Ghost"),
        grand_total=_evidence(Money(amount="5.00")),
        lines=[InvoiceLine(description="Ghost")],
    )
    result_b = score_case(case_b, predicted_b, DocumentType.PURCHASE_INVOICE)

    # Expected lines must be distinct objects from case A's line for clarity;
    # equality below is by value, counted positionally.
    case_c = _case(
        "c",
        DocumentType.PURCHASE_INVOICE,
        EvidencedInvoiceExtraction(
            supplier_name=_evidence("Beta"),
            invoice_number=_evidence("INV-3"),
            lines=[widget, InvoiceLine(description="Gadgets")],
        ),
    )
    result_c = score_case(case_c, None, DocumentType.UNKNOWN)

    return [result_a, result_b, result_c]


def test_score_case_classification_flags() -> None:
    result_a, result_b, result_c = _synthetic_results()
    assert (result_a.classification_correct, result_a.is_false_positive, result_a.is_missed) == (
        True,
        False,
        False,
    )
    # Expected UNKNOWN, predicted invoice-family -> false positive.
    assert (result_b.classification_correct, result_b.is_false_positive, result_b.is_missed) == (
        False,
        True,
        False,
    )
    # Expected invoice-family, predicted UNKNOWN -> missed.
    assert (result_c.classification_correct, result_c.is_false_positive, result_c.is_missed) == (
        False,
        False,
        True,
    )


def test_score_case_wrong_but_in_family_is_neither_fp_nor_missed() -> None:
    case = _case("x", DocumentType.PURCHASE_INVOICE, EvidencedInvoiceExtraction())
    result = score_case(case, EvidencedInvoiceExtraction(), DocumentType.SALES_INVOICE)
    assert result.classification_correct is False
    assert result.is_false_positive is False
    assert result.is_missed is False


def test_aggregate_arithmetic() -> None:
    """Hand-computed over the three synthetic cases:

    - supplier_name: A correct, B hallucinated, C missed -> 1/3
    - supplier_gstin: only A predicts one, invalid -> 0/1, gstin rate 0/1
    - invoice_number: A correct, C missed -> 1/2 (B absent on both sides)
    - invoice_date: only A, wrong -> 0/1
    - grand_total: A correct (100.00 == 100.0), B hallucinated -> 1/2
    - currency: INR on both sides in all three cases -> 3/3
    - every other field: absent everywhere -> 0/0 (accuracy null)
    - classification: 1 correct of 3, 1 false positive (B), 1 missed (C)
    - evidence: A has 5 paged expected fields, 4 covered (invoice_number
      predicted without a page); C has 2, none covered; B has 0 -> 4/7
    - lines: expected 1+0+2=3, predicted 1+1+0=2, exact matches 1 (A)
    """
    report = aggregate(_synthetic_results())

    assert report["cases"] == 3
    per_field = report["per_field"]
    assert per_field["supplier_name"] == {
        "correct": 1,
        "total": 3,
        "accuracy": pytest.approx(1 / 3),
    }
    assert per_field["supplier_gstin"] == {"correct": 0, "total": 1, "accuracy": 0.0}
    assert per_field["invoice_number"] == {"correct": 1, "total": 2, "accuracy": 0.5}
    assert per_field["invoice_date"] == {"correct": 0, "total": 1, "accuracy": 0.0}
    assert per_field["grand_total"] == {"correct": 1, "total": 2, "accuracy": 0.5}
    assert per_field["currency"] == {"correct": 3, "total": 3, "accuracy": 1.0}
    for field_name in (
        "buyer_name",
        "buyer_gstin",
        "due_date",
        "taxable_value",
        "cgst",
        "sgst",
        "igst",
    ):
        assert per_field[field_name] == {"correct": 0, "total": 0, "accuracy": None}

    classification = report["classification"]
    assert classification["correct"] == 1
    assert classification["total"] == 3
    assert classification["accuracy"] == pytest.approx(1 / 3)
    assert classification["false_positive"] == 1
    assert classification["missed"] == 1

    assert report["evidence_coverage"] == pytest.approx(4 / 7)
    assert report["gstin_valid_rate"] == 0.0
    assert report["line_items"] == {
        "expected_total": 3,
        "predicted_total": 2,
        "exact_matches": 1,
    }


def test_aggregate_empty_is_null_rates() -> None:
    report = aggregate([])
    assert report["cases"] == 0
    assert report["classification"] == {
        "correct": 0,
        "total": 0,
        "accuracy": None,
        "false_positive": 0,
        "missed": 0,
    }
    assert report["evidence_coverage"] is None
    assert report["gstin_valid_rate"] is None
    assert report["line_items"] == {
        "expected_total": 0,
        "predicted_total": 0,
        "exact_matches": 0,
    }


# ---------------------------------------------------------------------------
# Gold dataset + CLI
# ---------------------------------------------------------------------------


def test_gold_v1_is_the_committed_four_case_dataset() -> None:
    cases = load_dataset(GOLD_V1_PATH)
    assert [case.id for case in cases] == [
        "gold-001-confident-purchase-invoice",
        "gold-002-confident-purchase-invoice",
        "gold-003-low-confidence-purchase-invoice",
        "gold-004-unknown-content",
    ]
    assert cases[0].sha256 == "5d4c0d89a79f2630041626d3fa1bbf20803e18906830f67fd69a0378ff062260"
    assert cases[-1].expected_document_type is DocumentType.UNKNOWN
    # Every committed case now carries bytes whose sha256 matches its key.
    for case in cases:
        content = case.content
        assert content is not None
        assert hashlib.sha256(content).hexdigest() == case.sha256


def test_run_dataset_gold_v1() -> None:
    report = run_dataset("gold-v1")
    assert report["dataset"] == "gold-v1"
    assert report["version"] == 1
    assert report["cases"] == 4
    present = {name: stats for name, stats in report["per_field"].items() if stats["total"] > 0}
    assert present
    assert all(stats["accuracy"] == 1.0 for stats in present.values())
    # Low-confidence (0.5) invoice is gated to UNKNOWN -> missed.
    assert report["classification"] == {
        "correct": 3,
        "total": 4,
        "accuracy": 0.75,
        "false_positive": 0,
        "missed": 1,
    }
    assert report["evidence_coverage"] == 1.0
    assert report["gstin_valid_rate"] == 1.0
    assert report["line_items"] == {
        "expected_total": 4,
        "predicted_total": 4,
        "exact_matches": 4,
    }
    by_id = {entry["id"]: entry for entry in report["case_results"]}
    low = by_id["gold-003-low-confidence-purchase-invoice"]
    assert low["predicted_document_type"] == "UNKNOWN"
    assert low["missed"] is True
    assert low["prediction_error"] is None


def test_cli_main_gold_v1_prints_report(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--dataset", "gold-v1"]) == 0
    report = json.loads(capsys.readouterr().out)
    assert report["cases"] == 4
    present = {name: stats for name, stats in report["per_field"].items() if stats["total"] > 0}
    assert present
    assert all(stats["accuracy"] == 1.0 for stats in present.values())


def test_cli_main_output_file(
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    output = tmp_path / "report.json"
    assert main(["--dataset", "gold-v1", "--output", str(output)]) == 0
    printed = json.loads(capsys.readouterr().out)
    written = json.loads(output.read_text(encoding="utf-8"))
    assert written == printed
    assert written["cases"] == 4


def test_cli_main_missing_dataset_returns_2(
    capsys: pytest.CaptureFixture[str],
) -> None:
    assert main(["--dataset", "no-such-dataset"]) == 2
    assert "error:" in capsys.readouterr().err


def test_cli_main_openrouter_without_key_returns_2(
    capsys: pytest.CaptureFixture[str],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    assert main(["--dataset", "gold-v1", "--provider", "openrouter"]) == 2
    assert "OPENROUTER_API_KEY is required" in capsys.readouterr().err


class _FakeExtractor:
    """Hand-written protocol fake: canned costs/latencies + one failure.

    Content ``b"good"`` classifies (cost 0.001, 100ms) and extracts (cost
    0.002, 50ms). Content ``b"bad"`` classifies fine (no cost reported)
    then raises ``ProviderOutputError`` carrying cost 0.004 / 300ms.
    Content ``b"silent"`` classifies and extracts with no cost/latency.
    """

    def classify(self, *, filename: str, mime_type: str, content: bytes) -> ClassificationResult:
        _ = (filename, mime_type)
        if content == b"good":
            return ClassificationResult(
                DocumentType.PURCHASE_INVOICE,
                Decimal("0.95"),
                cost_usd=Decimal("0.001"),
                latency_ms=100,
                served_model="fake-model",
            )
        return ClassificationResult(
            DocumentType.PURCHASE_INVOICE, Decimal("0.95"), served_model="fake-model"
        )

    def extract(
        self, *, document_type: DocumentType, filename: str, content: bytes
    ) -> ExtractionOutput:
        _ = (document_type, filename)
        if content == b"bad":
            exc = ProviderOutputError("synthetic malformed output")
            exc.cost_usd = Decimal("0.004")
            exc.latency_ms = 300
            exc.attempts = 1
            raise exc
        if content == b"good":
            cost, latency = Decimal("0.002"), 50
        else:
            cost, latency = None, None
        return ExtractionOutput(
            extraction=EvidencedInvoiceExtraction(
                supplier_name=_evidence("Acme"),
            ),
            metadata=ExtractionMetadata(provider="fake", model_name="fake-model"),
            confidence=Decimal("0.9"),
            cost_usd=cost,
            latency_ms=latency,
            served_model="fake-model",
        )


def test_fake_extractor_cost_latency_failure_aggregation() -> None:
    """Hand-computed over good/bad/silent through score_case+aggregate:

    - costs present: good 0.001+0.002=0.003, bad 0.004 -> total 0.007;
      silent missing -> cost_missing_rate 1/3.
    - latencies present: [150 good sum, 300 bad] -> p50 nearest-rank
      ceil(0.5*2)=1 -> 150; p95 ceil(0.95*2)=2 -> 300.
    - failure kinds: {"ProviderOutputError": 1} (bad extract only).
    """
    extractor = _FakeExtractor()
    contents = {"good": b"good", "bad": b"bad", "silent": b"silent"}
    results: list[CaseResult] = []
    for case_id, content in contents.items():
        case = _case(
            case_id,
            DocumentType.PURCHASE_INVOICE,
            EvidencedInvoiceExtraction(supplier_name=_evidence("Acme")),
        )
        classification = extractor.classify(
            filename=case.filename, mime_type=case.mime_type, content=content
        )
        cost = classification.cost_usd
        latency = classification.latency_ms
        failure_kind: str | None = None
        error: str | None = None
        predicted: EvidencedInvoiceExtraction | None = None
        try:
            output = extractor.extract(
                document_type=classification.document_type,
                filename=case.filename,
                content=content,
            )
            predicted = output.extraction
            if output.cost_usd is not None:
                cost = output.cost_usd if cost is None else cost + output.cost_usd
            if output.latency_ms is not None:
                latency = output.latency_ms if latency is None else latency + output.latency_ms
        except ProviderOutputError as exc:
            error = str(exc)
            failure_kind = type(exc).__name__
            if exc.cost_usd is not None:
                cost = exc.cost_usd if cost is None else cost + exc.cost_usd
            if exc.latency_ms is not None:
                latency = exc.latency_ms if latency is None else latency + exc.latency_ms
        results.append(
            score_case(
                case,
                predicted,
                classification.document_type,
                prediction_error=error,
                cost_usd=cost,
                latency_ms=latency,
                failure_kind=failure_kind,
            )
        )

    by_id = {result.case_id: result for result in results}
    assert by_id["good"].cost_usd == Decimal("0.003")
    assert by_id["good"].latency_ms == 150
    assert by_id["bad"].failure_kind == "ProviderOutputError"
    assert by_id["bad"].cost_usd == Decimal("0.004")
    assert by_id["silent"].cost_usd is None

    report = aggregate(results)
    assert report["cost_total_usd"] == "0.007"
    assert report["cost_missing_rate"] == pytest.approx(1 / 3)
    assert report["latency_p50"] == 150
    assert report["latency_p95"] == 300
    assert report["failure_rate_by_kind"] == {"ProviderOutputError": 1}
