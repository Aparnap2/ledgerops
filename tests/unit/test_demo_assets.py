"""The demo assets are committed artefacts: pin them so they cannot drift.

`demo/documents/*.pdf` are synthetic payloads; `demo/fixtures/extraction.json`
is the stub-provider fixture keyed by content SHA-256. If either file is
edited (or a fixture key stops matching its payload), the demo silently
stops producing the advertised scenarios. These tests fail instead.
"""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path

import pytest
from contracts.extraction.models import EvidencedInvoiceExtraction, FieldEvidence, Money
from scripts.demo_seed import UPLOAD_ORDER

pytestmark = pytest.mark.unit

REPO_ROOT = Path(__file__).resolve().parents[2]
DEMO = REPO_ROOT / "demo"
FIXTURES = DEMO / "fixtures" / "extraction.json"


def _fixtures() -> dict[str, dict[str, object]]:
    raw = json.loads(FIXTURES.read_text())
    assert isinstance(raw, dict), "demo fixture file must contain an object"
    fixtures: dict[str, dict[str, object]] = {}
    for key, value in raw.items():
        assert isinstance(value, dict), f"fixture {key!r} must be an object"
        fixtures[str(key)] = dict(value)
    return fixtures


def _money(evidence: FieldEvidence[Money] | None, label: str) -> Decimal:
    """Amount of a money field, failing loudly when the scenario omitted it."""
    assert evidence is not None, f"{label} missing"
    assert evidence.value is not None, f"{label} has no value"
    return evidence.value.amount


def _text(evidence: FieldEvidence[str] | None, label: str) -> str:
    assert evidence is not None, f"{label} missing"
    assert evidence.value is not None, f"{label} has no value"
    return evidence.value


def _extraction(payload: dict[str, object]) -> EvidencedInvoiceExtraction:
    raw = payload["extraction_json"]
    assert isinstance(raw, str)
    return EvidencedInvoiceExtraction.model_validate(json.loads(raw))


def _by_filename() -> dict[str, EvidencedInvoiceExtraction]:
    fixtures = _fixtures()
    extracted: dict[str, EvidencedInvoiceExtraction] = {}
    for filename, _client, _expectation in UPLOAD_ORDER:
        digest = hashlib.sha256((DEMO / "documents" / filename).read_bytes()).hexdigest()
        assert digest in fixtures, f"{filename} has no fixture entry (hash {digest})"
        extracted[filename] = _extraction(fixtures[digest])
    return extracted


def test_every_demo_document_has_a_matching_fixture() -> None:
    fixtures = _fixtures()
    for filename, _client, _expectation in UPLOAD_ORDER:
        digest = hashlib.sha256((DEMO / "documents" / filename).read_bytes()).hexdigest()
        assert digest in fixtures
        assert fixtures[digest]["document_type"] == "PURCHASE_INVOICE"


def test_fixtures_are_not_shared_between_payloads() -> None:
    payloads = [(DEMO / "documents" / name).read_bytes() for name, _, _ in UPLOAD_ORDER]
    assert len({hashlib.sha256(p).hexdigest() for p in payloads}) == len(payloads)
    assert len(_fixtures()) == len(payloads)


def test_clean_scenario_reconciles_and_is_alone_in_its_invoice_identity() -> None:
    docs = _by_filename()
    clean = docs["clean-purchase-invoice.pdf"]
    assert _money(clean.grand_total, "clean grand_total") == (
        _money(clean.taxable_value, "clean taxable_value")
        + _money(clean.cgst, "clean cgst")
        + _money(clean.sgst, "clean sgst")
    ), "clean scenario must reconcile (otherwise the demo's happy path is not happy)"
    # No other demo document may share this invoice identity, or the clean
    # case would be flagged as a duplicate candidate at seed time.
    for name, doc in docs.items():
        if name == "clean-purchase-invoice.pdf":
            continue
        assert _text(doc.supplier_name, name) != _text(clean.supplier_name, name) or _text(
            doc.invoice_number, name
        ) != _text(clean.invoice_number, name), (
            f"{name} duplicates the clean invoice; the clean scenario would not pass"
        )


def test_every_scenario_reconciles_line_tax_against_its_components() -> None:
    """VAL-007 would flag a line whose tax does not match its components.

    Every scenario here is about one deliberate defect, so none of them may
    carry an accidental line-tax mismatch as well.
    """
    for name, doc in _by_filename().items():
        for index, line in enumerate(doc.lines):
            rate = line.tax_rate
            tax = line.tax_amount
            taxable = line.taxable_value
            assert rate is not None and tax is not None and taxable is not None, (
                f"{name} line {index} is missing rate/tax/taxable"
            )
            assert tax.amount == (taxable.amount * rate / Decimal("100")).quantize(
                Decimal("0.01")
            ), f"{name} line {index} tax does not match taxable x rate (VAL-007)"


def test_missing_total_scenario_omits_grand_total() -> None:
    missing = _by_filename()["missing-total-invoice.pdf"]
    assert missing.grand_total is None or missing.grand_total.value is None, (
        "missing-total scenario must omit grand_total (VAL-001)"
    )


def test_total_mismatch_scenario_does_not_reconcile() -> None:
    mismatch = _by_filename()["total-mismatch-invoice.pdf"]
    declared = (
        _money(mismatch.taxable_value, "mismatch taxable_value")
        + _money(mismatch.cgst, "mismatch cgst")
        + _money(mismatch.sgst, "mismatch sgst")
    )
    assert _money(mismatch.grand_total, "mismatch grand_total") != declared, (
        "total-mismatch scenario must not reconcile (VAL-008)"
    )


def test_duplicate_pair_shares_one_invoice_identity() -> None:
    docs = _by_filename()
    original = docs["duplicate-original-invoice.pdf"]
    resubmitted = docs["duplicate-resubmitted-invoice.pdf"]
    assert _text(original.supplier_name, "original supplier") == _text(
        resubmitted.supplier_name, "resubmitted supplier"
    )
    assert _text(original.invoice_number, "original number") == _text(
        resubmitted.invoice_number, "resubmitted number"
    ), "the resubmitted copy must reuse the original's number (VAL-009)"
    assert (
        hashlib.sha256(
            (DEMO / "documents" / "duplicate-original-invoice.pdf").read_bytes()
        ).digest()
        != hashlib.sha256(
            (DEMO / "documents" / "duplicate-resubmitted-invoice.pdf").read_bytes()
        ).digest()
    ), "the copies must differ byte-wise so this is not trivial intake dedupe"


@pytest.mark.parametrize(
    ("uploaded_first", "uploaded_second"),
    [("duplicate-original-invoice.pdf", "duplicate-resubmitted-invoice.pdf")],
)
def test_upload_order_sends_the_original_before_its_copy(
    uploaded_first: str, uploaded_second: str
) -> None:
    names = [name for name, _, _ in UPLOAD_ORDER]
    assert names.index(uploaded_first) < names.index(uploaded_second)


def test_demo_seed_has_no_hardcoded_password_default() -> None:
    """The shared demo password default must not come back (GitGuardian)."""
    import scripts.demo_seed as demo_seed

    assert not hasattr(demo_seed, "DEFAULT_DEMO_PASSWORD")


def test_demo_password_env_override(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEMO_OWNER_PASSWORD", "env-override")
    import scripts.demo_seed as demo_seed

    assert demo_seed.demo_password() == "env-override"


def test_demo_password_reads_persisted_random_password(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    password_file = tmp_path / "demo-password"
    password_file.write_text("persisted-random-pass\n")
    monkeypatch.delenv("DEMO_OWNER_PASSWORD", raising=False)
    import scripts.demo_seed as demo_seed

    monkeypatch.setattr(demo_seed, "DEMO_PASSWORD_FILE", password_file)
    assert demo_seed.demo_password() == "persisted-random-pass"


def test_demo_password_missing_raises(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEMO_OWNER_PASSWORD", raising=False)
    import scripts.demo_seed as demo_seed

    monkeypatch.setattr(demo_seed, "DEMO_PASSWORD_FILE", Path("/nonexistent/demo-password"))
    with pytest.raises(demo_seed.DemoSeedError):
        demo_seed.demo_password()


def test_demo_compose_has_no_user_override_or_shared_password_default() -> None:
    compose = (REPO_ROOT / "docker-compose.demo.yml").read_text()
    assert "DEMO_POSTGRES_USER" not in compose
    assert "ledgerops_demo_local" not in compose
    assert "POSTGRES_USER: ledgerops_owner" in compose
