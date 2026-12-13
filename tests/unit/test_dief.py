"""DIEF tests: synthetic plumbing corpus, stage records, failure handling.

The synthetic corpus is plumbing evidence only — these tests prove the
evaluation harness runs stage by stage and records failures honestly. They
make no invoice-accuracy claims (see
``docs/DOCUMENT_INTELLIGENCE_EVALUATION.md``).
"""

import hashlib
import json
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, cast

import pytest
from evals.dief.corpus import CorpusError, load_corpus
from evals.dief.models import StageRecord
from evals.dief.runner import main, run_corpus
from evals.dief.synthetic import generate_synthetic_corpus

pytestmark = pytest.mark.unit

_BORN_DIGITAL_1PAGE = "synthetic-born-digital-1page"


@pytest.fixture(scope="module")
def synthetic_corpus(tmp_path_factory: pytest.TempPathFactory) -> Path:
    """The generated synthetic corpus (read-only for every test using it)."""
    out = tmp_path_factory.mktemp("dief-corpus") / "corpus"
    generate_synthetic_corpus(out)
    return out


def _copy_corpus(src: Path, dst_name: str, tmp_path: Path) -> Path:
    dst = tmp_path / dst_name
    shutil.copytree(src, dst)
    return dst


def _load_manifest(corpus_dir: Path) -> dict[str, Any]:
    loaded: dict[str, Any] = json.loads((corpus_dir / "manifest.json").read_text(encoding="utf-8"))
    return loaded


def _write_manifest(corpus_dir: Path, manifest: dict[str, Any]) -> None:
    (corpus_dir / "manifest.json").write_text(
        json.dumps(manifest, indent=2) + "\n", encoding="utf-8"
    )


def _simple_corpus(
    directory: Path,
    *,
    content: bytes,
    filename: str = "document.pdf",
    source_kind: str = "synthetic-rendered",
) -> Path:
    """Write a one-case corpus with a correct sha256 for arbitrary bytes."""
    directory.mkdir(parents=True, exist_ok=True)
    (directory / filename).write_bytes(content)
    manifest = {
        "version": 1,
        "cases": [
            {
                "id": "simple-case",
                "file": filename,
                "sha256": hashlib.sha256(content).hexdigest(),
                "source_kind": source_kind,
                "gold": {
                    "document_type": "PURCHASE_INVOICE",
                    "critical": {"invoice_number": "INV-9999"},
                    "evidence": [{"field": "invoice_number", "page": 1, "source_text": "INV-9999"}],
                },
            }
        ],
    }
    _write_manifest(directory, manifest)
    return directory


def _case_by_id(report: dict[str, Any], case_id: str) -> dict[str, Any]:
    for case in report["cases"]:
        if case["id"] == case_id:
            return cast(dict[str, Any], case)
    raise AssertionError(f"case {case_id!r} not in report")


# --- synthetic corpus ---------------------------------------------------------


def test_synthetic_corpus_loads_without_real_documents(synthetic_corpus: Path) -> None:
    corpus = load_corpus(synthetic_corpus)

    assert corpus.corpus_has_real_documents is False
    assert {case.source_kind.value for case in corpus.cases} == {"synthetic-rendered"}
    assert {case.id for case in corpus.cases} >= {
        _BORN_DIGITAL_1PAGE,
        "synthetic-born-digital-2page",
    }
    first = corpus.cases[0]
    assert first.gold.critical["invoice_number"] == "INV-1001"
    assert first.gold.critical["grand_total"] == "118.00"
    assert first.gold.evidence[0].source_text == "Acme Supplies"


def test_synthetic_generation_is_deterministic(tmp_path: Path) -> None:
    first_dir = tmp_path / "first"
    second_dir = tmp_path / "second"
    generate_synthetic_corpus(first_dir)
    generate_synthetic_corpus(second_dir)

    first_files = sorted(p.name for p in first_dir.iterdir())
    second_files = sorted(p.name for p in second_dir.iterdir())
    assert first_files == second_files
    for name in first_files:
        assert (first_dir / name).read_bytes() == (second_dir / name).read_bytes()


def test_loader_records_real_documents(tmp_path: Path) -> None:
    corpus_dir = _simple_corpus(
        tmp_path / "real-corpus",
        content=b"bytes-of-a-real-scan-placeholder",
        filename="scan.png",
        source_kind="real-scan",
    )

    corpus = load_corpus(corpus_dir)

    assert corpus.corpus_has_real_documents is True


# --- corpus validation --------------------------------------------------------


def test_loader_rejects_sha_mismatch_on_tampered_file(
    tmp_path: Path, synthetic_corpus: Path
) -> None:
    corpus_dir = _copy_corpus(synthetic_corpus, "tampered", tmp_path)
    manifest = _load_manifest(corpus_dir)
    target: Path = corpus_dir / str(manifest["cases"][0]["file"])
    target.write_bytes(target.read_bytes() + b"tampered")

    with pytest.raises(CorpusError, match="sha256 mismatch"):
        load_corpus(corpus_dir)


@pytest.mark.parametrize(
    ("mutation", "match"),
    [
        ("duplicate_id", "duplicate case id"),
        ("bad_source_kind", "unknown source_kind"),
        ("nonstring_critical", "must be a string"),
        ("bad_version", "version must be the integer 1"),
    ],
)
def test_loader_rejects_invalid_manifests(
    tmp_path: Path, synthetic_corpus: Path, mutation: str, match: str
) -> None:
    corpus_dir = _copy_corpus(synthetic_corpus, f"invalid-{mutation}", tmp_path)
    manifest = _load_manifest(corpus_dir)
    if mutation == "duplicate_id":
        manifest["cases"][1]["id"] = manifest["cases"][0]["id"]
    elif mutation == "bad_source_kind":
        manifest["cases"][0]["source_kind"] = "real-synthetic"
    elif mutation == "nonstring_critical":
        manifest["cases"][0]["gold"]["critical"]["grand_total"] = 118
    else:
        manifest["version"] = 2
    _write_manifest(corpus_dir, manifest)

    with pytest.raises(CorpusError, match=match):
        load_corpus(corpus_dir)


def test_runner_cli_exit_2_on_corpus_validation_failure(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    corpus_dir = _simple_corpus(tmp_path / "corpus", content=b"some bytes")
    manifest = _load_manifest(corpus_dir)
    (corpus_dir / "document.pdf").write_bytes(b"different bytes")
    assert manifest["cases"][0]["sha256"] != hashlib.sha256(b"different bytes").hexdigest()

    exit_code = main(
        [
            "--corpus",
            str(corpus_dir),
            "--parsers",
            "tesseract",
            "--extractor",
            "none",
            "--output",
            str(tmp_path / "report.json"),
        ]
    )

    assert exit_code == 2
    assert "sha256 mismatch" in capsys.readouterr().err


# --- runner: happy path and failure recording -------------------------------


def test_runner_tesseract_no_extractor_records_stages(synthetic_corpus: Path) -> None:
    report = run_corpus(synthetic_corpus, parsers=("tesseract",), extractor="none")

    assert report["framework_version"] == "dief/v1"
    assert report["corpus_has_real_documents"] is False
    assert report["aggregates"]["intervention_rate"] == 1.0
    assert report["aggregates"]["extraction"]["cases_with_extraction"] == 0
    assert report["aggregates"]["extraction"]["per_field"]["grand_total"]["precision"] is None

    born_digital = _case_by_id(report, _BORN_DIGITAL_1PAGE)
    stages = born_digital["stages"]
    for expected in (
        "ingest",
        "parse:tesseract",
        "ocr:tesseract",
        "layout:tesseract",
        "normalization:tesseract",
        "evidence:tesseract",
        "extraction",
        "validation",
        "human_intervention",
    ):
        assert expected in stages, expected
    assert stages["parse:tesseract"]["error_class"] is None
    assert stages["parse:tesseract"]["output_sha256"]
    assert stages["extraction"]["status"] == "skipped"
    assert stages["extraction"]["metrics"]["reason"] == "not requested"
    # Plumbing evidence only: the born-digital text survives OCR on page 1.
    assert stages["evidence:tesseract"]["metrics"]["page_match_rate"] > 0
    assert stages["human_intervention"]["metrics"]["required"] is True


def test_stub_extractor_unknown_sha_is_unavailable_not_error(
    synthetic_corpus: Path,
) -> None:
    report = run_corpus(synthetic_corpus, parsers=("tesseract",), extractor="stub")

    born_digital = _case_by_id(report, _BORN_DIGITAL_1PAGE)
    extraction = born_digital["stages"]["extraction"]

    assert extraction["status"] == "unavailable"
    assert extraction["error_class"] is None
    assert extraction["metrics"]["available"] is False
    assert "no stub fixture" in extraction["metrics"]["reason"]
    assert report["aggregates"]["extraction"]["cases_with_extraction"] == 0
    assert report["aggregates"]["intervention_rate"] == 1.0


def test_stub_extractor_hit_scores_critical_and_runs_validation(
    tmp_path: Path, synthetic_corpus: Path
) -> None:
    corpus_dir = _copy_corpus(synthetic_corpus, "single-case", tmp_path)
    manifest = _load_manifest(corpus_dir)
    manifest["cases"] = manifest["cases"][:1]
    _write_manifest(corpus_dir, manifest)
    sha256 = str(manifest["cases"][0]["sha256"])

    def evidenced(value: Any) -> dict[str, Any]:
        return {"value": value, "page": 1, "confidence": "0.9"}

    def money(amount: str) -> dict[str, Any]:
        return evidenced({"amount": amount, "currency": "INR"})

    extraction_json = json.dumps(
        {
            "supplier_name": evidenced("Acme Supplies"),
            "supplier_gstin": evidenced("29ABCDE1234F1Z5"),
            "invoice_number": evidenced("INV-1001"),
            "invoice_date": evidenced("2026-12-01"),
            "taxable_value": money("100.00"),
            "cgst": money("9.00"),
            "sgst": money("9.00"),
            "grand_total": money("118.00"),
            "lines": [
                {
                    "description": "Synthetic services",
                    "quantity": "1",
                    "unit_price": {"amount": "100.00", "currency": "INR"},
                    "taxable_value": {"amount": "100.00", "currency": "INR"},
                    "tax_rate": "18",
                    "tax_amount": {"amount": "18.00", "currency": "INR"},
                    "total_amount": {"amount": "118.00", "currency": "INR"},
                }
            ],
        }
    )
    fixtures_path = tmp_path / "fixtures.json"
    fixtures_path.write_text(
        json.dumps(
            {
                sha256: {
                    "document_type": "PURCHASE_INVOICE",
                    "confidence": "0.9",
                    "extraction_json": extraction_json,
                }
            }
        ),
        encoding="utf-8",
    )

    report = run_corpus(
        corpus_dir,
        parsers=("tesseract",),
        extractor="stub",
        fixtures_path=fixtures_path,
    )

    case = _case_by_id(report, _BORN_DIGITAL_1PAGE)
    extraction = case["stages"]["extraction"]
    assert extraction["status"] == "ok"
    assert extraction["metrics"]["critical"]["grand_total"] is True
    assert extraction["metrics"]["mismatches"] == []
    per_field = report["aggregates"]["extraction"]["per_field"]
    assert per_field["grand_total"] == {
        "tp": 1,
        "fp": 0,
        "fn": 0,
        "precision": 1.0,
        "recall": 1.0,
        "f1": 1.0,
    }

    validation = case["stages"]["validation"]
    assert validation["status"] == "ok"
    assert validation["transformation_version"] == "rules/v1"
    assert validation["metrics"]["issues_count"] == len(validation["metrics"]["issue_codes"])
    expected_rate = 1.0 if validation["metrics"]["issues_count"] > 0 else 0.0
    assert report["aggregates"]["intervention_rate"] == expected_rate


# --- document-level outcomes ----------------------------------------------------


def test_document_outcomes_without_extraction_are_zero_not_null(
    synthetic_corpus: Path,
) -> None:
    report = run_corpus(synthetic_corpus, parsers=("tesseract",), extractor="none")

    outcomes = report["aggregates"]["document_outcomes"]

    assert outcomes["cases_total"] == len(report["cases"])
    # Extraction unavailable for every case: exact zeros, not nulls.
    assert outcomes["all_critical_correct_pct"] == 0.0
    assert outcomes["simulated_approved_pct"] == 0.0
    assert outcomes["simulated_approved_and_exported_pct"] == 0.0
    assert outcomes["cost_per_approved_document_usd"] is None
    assert outcomes["blocked_by_validation_pct"] == 0.0
    assert outcomes["requiring_human_correction_pct"] == 1.0
    assert outcomes["requiring_human_correction_pct"] == report["aggregates"]["intervention_rate"]
    assert isinstance(outcomes["median_processing_seconds"], float)
    assert isinstance(outcomes["p95_processing_seconds"], float)
    assert outcomes["p95_processing_seconds"] >= outcomes["median_processing_seconds"] >= 0.0
    # No eligible case (extraction + gold) for any field: null rates, keys present.
    exact_match = outcomes["critical_field_exact_match"]
    assert set(exact_match) == {
        "supplier_name",
        "supplier_gstin",
        "invoice_number",
        "invoice_date",
        "taxable_value",
        "grand_total",
    }
    assert all(value is None for value in exact_match.values())


def test_document_outcomes_stub_hit_hand_computed(tmp_path: Path, synthetic_corpus: Path) -> None:
    corpus_dir = _copy_corpus(synthetic_corpus, "two-case", tmp_path)
    manifest = _load_manifest(corpus_dir)
    manifest["cases"] = manifest["cases"][:2]
    _write_manifest(corpus_dir, manifest)
    sha_first = str(manifest["cases"][0]["sha256"])
    sha_second = str(manifest["cases"][1]["sha256"])

    def evidenced(value: Any) -> dict[str, Any]:
        return {"value": value, "page": 1, "confidence": "0.9"}

    def money(amount: str) -> dict[str, Any]:
        return evidenced({"amount": amount, "currency": "INR"})

    def extraction_json(*, invoice_number: str, invoice_date: str, grand_total: str) -> str:
        return json.dumps(
            {
                "supplier_name": evidenced("Acme Supplies"),
                "supplier_gstin": evidenced("29ABCDE1234F1Z5"),
                "invoice_number": evidenced(invoice_number),
                "invoice_date": evidenced(invoice_date),
                "taxable_value": money("100.00"),
                "cgst": money("9.00"),
                "sgst": money("9.00"),
                "grand_total": money(grand_total),
                "lines": [
                    {
                        "description": "Synthetic services",
                        "quantity": "1",
                        "unit_price": {"amount": "100.00", "currency": "INR"},
                        "taxable_value": {"amount": "100.00", "currency": "INR"},
                        "tax_rate": "18",
                        "tax_amount": {"amount": "18.00", "currency": "INR"},
                        "total_amount": {"amount": "118.00", "currency": "INR"},
                    }
                ],
            }
        )

    # Case 1 matches its gold (INV-1001 / 2026-12-01 / 118.00) on every
    # critical field; case 2 matches except grand_total (999.00 vs gold 118.00).
    fixtures_path = tmp_path / "fixtures.json"
    fixtures_path.write_text(
        json.dumps(
            {
                sha_first: {
                    "document_type": "PURCHASE_INVOICE",
                    "confidence": "0.9",
                    "extraction_json": extraction_json(
                        invoice_number="INV-1001", invoice_date="2026-12-01", grand_total="118.00"
                    ),
                },
                sha_second: {
                    "document_type": "PURCHASE_INVOICE",
                    "confidence": "0.9",
                    "extraction_json": extraction_json(
                        invoice_number="INV-1002", invoice_date="2026-12-02", grand_total="999.00"
                    ),
                },
            }
        ),
        encoding="utf-8",
    )

    report = run_corpus(
        corpus_dir,
        parsers=("tesseract",),
        extractor="stub",
        fixtures_path=fixtures_path,
    )

    first = _case_by_id(report, _BORN_DIGITAL_1PAGE)
    second = _case_by_id(report, "synthetic-born-digital-2page")
    assert first["stages"]["extraction"]["metrics"]["mismatches"] == []
    assert second["stages"]["extraction"]["metrics"]["mismatches"] == ["grand_total"]
    # The stub reports no cost, so cost-per-approved must stay null.
    assert first["stages"]["extraction"]["metrics"]["cost_usd"] is None
    assert second["stages"]["extraction"]["metrics"]["cost_usd"] is None

    outcomes = report["aggregates"]["document_outcomes"]
    assert outcomes["cases_total"] == 2
    # Hand-computed: exactly one of the two cases is all-critical-correct.
    assert outcomes["all_critical_correct_pct"] == 0.5
    assert outcomes["cost_per_approved_document_usd"] is None
    assert outcomes["requiring_human_correction_pct"] == report["aggregates"]["intervention_rate"]

    def validation_blocked(case: dict[str, Any]) -> bool:
        validation = case["stages"]["validation"]
        return validation["status"] == "error" or (
            validation["status"] == "ok" and validation["metrics"].get("passed") is not True
        )

    expected_blocked = sum(1 for case in report["cases"] if validation_blocked(case)) / 2
    assert outcomes["blocked_by_validation_pct"] == expected_blocked

    first_validation = first["stages"]["validation"]
    assert first_validation["status"] == "ok"
    expected_approved_pct = (
        0.5
        if first_validation["metrics"]["passed"] is True
        and first_validation["metrics"]["issues_count"] == 0
        else 0.0
    )
    assert outcomes["simulated_approved_pct"] == expected_approved_pct
    assert outcomes["simulated_approved_and_exported_pct"] == expected_approved_pct

    exact_match = outcomes["critical_field_exact_match"]
    assert exact_match["grand_total"] == 0.5
    assert exact_match["invoice_number"] == 1.0
    assert exact_match["invoice_date"] == 1.0
    assert exact_match["supplier_name"] == 1.0
    assert exact_match["supplier_gstin"] == 1.0
    assert exact_match["taxable_value"] == 1.0


# --- corpus intake script -------------------------------------------------------


def test_intake_corpus_script_adds_valid_case_and_refuses_duplicate(tmp_path: Path) -> None:
    corpus_dir = tmp_path / "intake-corpus"
    source_file = tmp_path / "incoming" / "invoice-1001.pdf"
    source_file.parent.mkdir(parents=True)
    content = b"%PDF-1.4\nintake test bytes\n"
    source_file.write_bytes(content)
    gold: dict[str, Any] = {
        "document_type": "PURCHASE_INVOICE",
        "critical": {"invoice_number": "INV-1001", "grand_total": "118.00"},
        "evidence": [{"field": "invoice_number", "page": 1, "source_text": "Invoice INV-1001"}],
    }
    gold_path = tmp_path / "invoice-1001.gold.json"
    gold_path.write_text(json.dumps(gold), encoding="utf-8")

    repo_root = Path(__file__).resolve().parents[2]
    # Fixed argv list, shell=False; binary is the test interpreter (trusted).
    command = [
        sys.executable,
        "-m",
        "scripts.intake_corpus",
        "--corpus",
        str(corpus_dir),
        "--file",
        str(source_file),
        "--id",
        "real-1001",
        "--source-kind",
        "real-born-digital",
        "--gold",
        str(gold_path),
        "--source",
        "Example Accounting Ltd",
        "--permission-basis",
        "customer consent 2026-12",
        "--redaction-status",
        "redacted",
    ]
    completed = subprocess.run(  # noqa: S603
        command, cwd=repo_root, capture_output=True, text=True, check=False, shell=False
    )

    assert completed.returncode == 0, completed.stderr
    entry: dict[str, Any] = json.loads(completed.stdout)
    expected_sha256 = hashlib.sha256(content).hexdigest()
    assert entry["id"] == "real-1001"
    assert entry["file"] == "invoice-1001.pdf"
    assert entry["sha256"] == expected_sha256
    assert entry["source_kind"] == "real-born-digital"
    assert entry["gold"] == gold
    assert entry["provenance"] == {
        "source": "Example Accounting Ltd",
        "permission_basis": "customer consent 2026-12",
        "redaction_status": "redacted",
    }
    assert (corpus_dir / "invoice-1001.pdf").read_bytes() == content
    assert _load_manifest(corpus_dir)["cases"] == [entry]

    corpus = load_corpus(corpus_dir)
    assert [case.id for case in corpus.cases] == ["real-1001"]
    assert corpus.cases[0].sha256 == expected_sha256
    assert corpus.cases[0].provenance["permission_basis"] == "customer consent 2026-12"
    assert corpus.corpus_has_real_documents is True

    manifest_before = (corpus_dir / "manifest.json").read_text(encoding="utf-8")
    duplicate = subprocess.run(  # noqa: S603
        command, cwd=repo_root, capture_output=True, text=True, check=False, shell=False
    )

    assert duplicate.returncode != 0
    assert "already exists" in duplicate.stderr
    assert (corpus_dir / "manifest.json").read_text(encoding="utf-8") == manifest_before


def test_garbage_bytes_record_parse_error_and_report_is_produced(
    tmp_path: Path,
) -> None:
    corpus_dir = _simple_corpus(
        tmp_path / "garbage-corpus",
        content=b"this is not a pdf document at all\n",
        filename="garbage.pdf",
    )

    report = run_corpus(corpus_dir, parsers=("tesseract",), extractor="none")
    case = _case_by_id(report, "simple-case")
    stages = case["stages"]

    assert stages["parse:tesseract"]["status"] == "error"
    assert stages["parse:tesseract"]["error_class"] in {
        "config",
        "output",
        "transient",
        "unknown",
    }
    assert stages["layout:tesseract"]["status"] == "skipped"
    assert stages["human_intervention"]["metrics"]["required"] is True

    output_path = tmp_path / "report.json"
    exit_code = main(
        [
            "--corpus",
            str(corpus_dir),
            "--parsers",
            "tesseract",
            "--extractor",
            "none",
            "--output",
            str(output_path),
        ]
    )
    assert exit_code == 0
    written: dict[str, Any] = json.loads(output_path.read_text(encoding="utf-8"))
    assert written["cases"][0]["id"] == "simple-case"


def test_openrouter_without_allow_live_is_skipped_never_called(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)
    corpus_dir = _simple_corpus(
        tmp_path / "garbage-corpus",
        content=b"this is not a pdf document at all\n",
        filename="garbage.pdf",
    )

    report = run_corpus(
        corpus_dir,
        parsers=("tesseract",),
        extractor="openrouter",
        allow_live=False,
    )

    extraction = _case_by_id(report, "simple-case")["stages"]["extraction"]
    assert extraction["status"] == "skipped"
    assert extraction["error_class"] is None
    assert "--allow-live" in extraction["metrics"]["reason"]


# --- stage model ----------------------------------------------------------------


def test_stage_record_defaults_are_explicit_nulls() -> None:
    record = StageRecord(stage="ingest")

    rendered = record.to_dict()

    assert rendered["status"] == "ok"
    assert rendered["input_sha256"] is None
    assert rendered["output_sha256"] is None
    assert rendered["error_class"] is None
    assert rendered["error"] is None
    assert rendered["metrics"] == {}


# --- statistical confidence, composition, split, failure cost ----------------


def test_wilson_interval_bounds() -> None:
    from evals.dief.runner import _wilson_interval

    assert _wilson_interval(0, 0) is None
    interval = _wilson_interval(0, 10)
    assert interval is not None
    lo, hi = interval
    assert lo == 0.0 and 0.0 < hi <= 1.0
    interval = _wilson_interval(10, 10)
    assert interval is not None
    lo, hi = interval
    assert 0.0 < lo < hi == 1.0
    interval = _wilson_interval(5, 10)
    assert interval is not None
    lo, hi = interval
    assert lo < 0.5 < hi


def test_outcomes_carry_intervals_and_composition(synthetic_corpus: Path) -> None:
    report = run_corpus(synthetic_corpus, parsers=("tesseract",), extractor="none")
    outcomes = report["aggregates"]["document_outcomes"]
    assert outcomes["approved_metric_kind"] == "simulated"
    assert outcomes["cases_total_n"] == 2
    for key in (
        "all_critical_correct_ci95",
        "requiring_human_correction_ci95",
        "blocked_by_validation_ci95",
        "simulated_approved_ci95",
        "simulated_approved_and_exported_ci95",
    ):
        interval = outcomes[key]
        assert interval is not None and len(interval) == 2
    # Intervention interval must bracket the point estimate.
    rate = report["aggregates"]["intervention_rate"]
    lo, hi = outcomes["requiring_human_correction_ci95"]
    assert lo <= rate <= hi
    composition = report["aggregates"]["corpus_composition"]
    assert composition["cases_total"] == 2
    assert composition["by_source_kind"] == {"synthetic-rendered": 2}
    assert composition["distinct_sha256"] == 2
    assert composition["duplicate_sha256_groups"] == 0
    assert composition["dominated_by_single_supplier"] is False
    import hashlib

    manifest_bytes = (synthetic_corpus / "manifest.json").read_bytes()
    assert composition["corpus_manifest_sha256"] == hashlib.sha256(manifest_bytes).hexdigest()
    assert report["corpus_manifest_sha256"] == composition["corpus_manifest_sha256"]


def test_split_filter_selects_heldout_only(synthetic_corpus: Path, tmp_path: Path) -> None:
    corpus_dir = _copy_corpus(synthetic_corpus, "split-case", tmp_path)
    manifest = _load_manifest(corpus_dir)
    assert len(manifest["cases"]) == 2
    manifest["cases"][0]["split"] = "dev"
    manifest["cases"][1]["split"] = "heldout"
    _write_manifest(corpus_dir, manifest)

    report = run_corpus(corpus_dir, parsers=("tesseract",), extractor="none", split="heldout")
    assert report["split"] == "heldout"
    assert report["aggregates"]["cases_total"] == 1
    assert [c["id"] for c in report["cases"]] == [manifest["cases"][1]["id"]]
    assert report["cases"][0]["split"] == "heldout"
    composition = report["aggregates"]["corpus_composition"]
    assert composition["by_split"] == {"dev": 0, "heldout": 1, "unsplit": 0}


def test_cost_per_approved_includes_failed_attempt_cost(
    synthetic_corpus: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Failed extraction attempts contribute their reported cost to the
    numerator (founder critique: cost/approved must not count only
    successful calls)."""
    import hashlib as _hashlib
    from decimal import Decimal
    from types import SimpleNamespace

    from contracts.extraction.models import (
        SCHEMA_VERSION,
        DocumentType,
        EvidencedInvoiceExtraction,
        ExtractionMetadata,
    )
    from evals.dief import runner as _runner
    from evals.dief.runner import _ExtractorBundle

    from backend.infrastructure.ai.protocols import (
        ClassificationResult,
        ExtractionOutput,
        ProviderUnavailable,
    )

    corpus_dir = _copy_corpus(synthetic_corpus, "cost-case", tmp_path)
    manifest = _load_manifest(corpus_dir)
    ok_sha = str(manifest["cases"][0]["sha256"])
    fail_sha = str(manifest["cases"][1]["sha256"])

    def evidenced(value: Any) -> dict[str, Any]:
        return {"value": value, "page": 1, "confidence": "0.9"}

    def money(amount: str) -> dict[str, Any]:
        return evidenced({"amount": amount, "currency": "INR"})

    extraction_obj = EvidencedInvoiceExtraction.model_validate(
        {
            "supplier_name": evidenced("Acme Supplies"),
            "supplier_gstin": evidenced("29ABCDE1234F1Z5"),
            "invoice_number": evidenced("INV-1001"),
            "invoice_date": evidenced("2026-12-01"),
            "taxable_value": money("100.00"),
            "cgst": money("9.00"),
            "sgst": money("9.00"),
            "grand_total": money("118.00"),
            "lines": [
                {
                    "description": "Synthetic services",
                    "quantity": "1",
                    "unit_price": {"amount": "100.00", "currency": "INR"},
                    "taxable_value": {"amount": "100.00", "currency": "INR"},
                    "tax_rate": "18",
                    "tax_amount": {"amount": "18.00", "currency": "INR"},
                    "total_amount": {"amount": "100.00", "currency": "INR"},
                }
            ],
        }
    )

    class _FakeExtractor:
        def classify(self, **kwargs: Any) -> ClassificationResult:
            return ClassificationResult(
                document_type=DocumentType.PURCHASE_INVOICE, confidence=Decimal("0.9")
            )

        def extract(self, *, content: bytes, **kwargs: Any) -> ExtractionOutput:
            digest = _hashlib.sha256(content).hexdigest()
            if digest == fail_sha:
                exc = ProviderUnavailable("provider down")
                exc.cost_usd = Decimal("0.01")
                raise exc
            assert digest == ok_sha
            return ExtractionOutput(
                extraction=extraction_obj,
                metadata=ExtractionMetadata(
                    provider="fake",
                    model_name="fake-model",
                    prompt_version="fake-v1",
                    schema_version=SCHEMA_VERSION,
                ),
                confidence=Decimal("0.9"),
                cost_usd=Decimal("0.02"),
            )

        def close(self) -> None:
            return None

    def _fake_bundle(mode: Any, **kwargs: Any) -> _ExtractorBundle:
        return _ExtractorBundle(
            mode="stub",
            extractor=_FakeExtractor(),
            transformation_version="fake/fake-model",
        )

    monkeypatch.setattr(_runner, "_build_extractor", _fake_bundle)

    def _fake_engine() -> Any:
        result = SimpleNamespace(
            passed=True,
            issues=[],
            ruleset_version="rules/v1",
        )
        result.model_dump_json = lambda: "{}"
        return SimpleNamespace(run=lambda *a, **k: result)

    monkeypatch.setattr(_runner, "build_default_engine", _fake_engine)

    report = run_corpus(corpus_dir, parsers=("tesseract",), extractor="stub")
    outcomes = report["aggregates"]["document_outcomes"]
    # Case 1 approved (all critical correct + validation passed); case 2
    # failed extraction. Cost numerator = 0.02 success + 0.01 failure.
    assert outcomes["simulated_approved_pct"] == 0.5
    assert outcomes["cost_per_approved_document_usd"] == "0.03"
    fail_case = _case_by_id(report, manifest["cases"][1]["id"])
    assert fail_case["stages"]["extraction"]["metrics"]["cost_usd"] == "0.01"
