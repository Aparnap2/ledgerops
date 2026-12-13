"""LiteParse OCR spike adapter: fakes for mapping, real parse for plumbing.

The fake-parser tests pin sorting/provenance/error taxonomy without the
optional package or native binary. The real-parse tests are skipped when
``liteparse`` or the ``tesseract`` binary is unavailable; run them with
``uv sync --extra liteparse``.
"""

import hashlib
import shutil
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest

from backend.infrastructure.ai import factory as factory_module
from backend.infrastructure.ai.ocr import liteparse_adapter as adapter_module
from backend.infrastructure.ai.ocr.liteparse_adapter import LiteParseOCRAdapter
from backend.infrastructure.ai.ocr.tesseract import TesseractOCRProvider
from backend.infrastructure.ai.protocols import ProviderConfigError
from backend.infrastructure.config import Settings

pytestmark = pytest.mark.unit

_SECRET = "SECRET-INVOICE-TEXT"


@dataclass
class _FakeItem:
    text: str
    x: float
    y: float
    width: float
    height: float
    confidence: float | None = None


@dataclass
class _FakePage:
    page_number: int
    text_items: list[_FakeItem] | None = None
    text: str = ""


@dataclass
class _FakeResult:
    pages: list[_FakePage] = field(default_factory=list)
    text: str = ""


class _FakeParser:
    """Parser-like double recording calls; returns or raises as configured."""

    def __init__(self, result: _FakeResult | None = None, error: Exception | None = None) -> None:
        self._result = result
        self._error = error
        self.calls: list[bytes] = []

    def parse(self, content: bytes) -> _FakeResult:
        self.calls.append(content)
        if self._error is not None:
            raise self._error
        assert self._result is not None
        return self._result


def _allow_tesseract(monkeypatch: pytest.MonkeyPatch) -> None:
    """Pretend the tesseract binary exists (fake parsers never invoke it)."""
    monkeypatch.setattr(adapter_module.shutil, "which", lambda _name: "/usr/bin/tesseract")


def _born_digital_pdf(pages_lines: list[list[str]]) -> bytes:
    """Handcraft a minimal valid multi-page PDF with Helvetica text lines."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kids = b" ".join(b"%d 0 R" % (3 + i * 2) for i in range(len(pages_lines)))
    objs.append(b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(pages_lines))
    font_obj = 3 + len(pages_lines) * 2
    for lines in pages_lines:
        stream_lines = ["BT /F1 16 Tf 72 700 Td 24 TL"]
        for index, line in enumerate(lines):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            if index:
                stream_lines.append("T*")
            stream_lines.append(f"({escaped}) Tj")
        stream_lines.append("ET")
        stream = "\n".join(stream_lines).encode()
        contents_obj = len(objs) + 2
        objs.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (contents_obj, font_obj)
        )
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    xref_pos = len(out)
    total = len(objs) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % total
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (total, xref_pos)
    return bytes(out)


def _unordered_result() -> _FakeResult:
    return _FakeResult(
        pages=[
            _FakePage(
                page_number=2,
                text_items=[_FakeItem("Page two", 10.0, 10.0, 50.0, 8.0, 0.5)],
                text="ignored when items present",
            ),
            _FakePage(
                page_number=1,
                text_items=[
                    _FakeItem("Second line", 10.0, 20.0, 60.0, 8.0, 0.75),
                    _FakeItem("First line", 50.0, 10.0, 60.0, 8.0),
                    _FakeItem("Same row, left cell", 5.0, 10.0, 40.0, 8.0, 0.9),
                ],
                text="ignored when items present",
            ),
        ]
    )


def test_sorts_pages_and_items_and_sets_provenance(monkeypatch: pytest.MonkeyPatch) -> None:
    _allow_tesseract(monkeypatch)
    parser = _FakeParser(_unordered_result())
    adapter = LiteParseOCRAdapter(parser_factory=lambda: parser)

    result = adapter.extract_text(content=b"%PDF-fake", mime_type="application/pdf")
    again = adapter.extract_text(content=b"%PDF-fake", mime_type="application/pdf")

    assert adapter.backend == "tesseract"
    assert [page.page_number for page in result.pages] == [1, 2]
    first = result.pages[0]
    assert first.text == "Same row, left cell\nFirst line\nSecond line"
    assert first.items is not None
    assert [(item.text, item.x, item.y) for item in first.items] == [
        ("Same row, left cell", 5.0, 10.0),
        ("First line", 50.0, 10.0),
        ("Second line", 10.0, 20.0),
    ]
    assert first.items[0].confidence == 0.9
    assert first.items[1].confidence is None
    assert result.pages[1].text == "Page two"
    assert result.parser_name == "liteparse"
    assert result.parser_backend == "tesseract"
    assert result.parser_version  # installed version or "unknown" fallback
    assert result.output_sha256 is not None
    assert len(result.output_sha256) == 64
    assert result.output_sha256 == again.output_sha256  # stable across runs


def test_page_without_items_falls_back_to_page_text_and_empty_preserved() -> None:
    # Fake parser: backend label avoids any host tesseract dependency.
    result_pages = _FakeResult(
        pages=[
            _FakePage(page_number=2, text_items=[], text=""),
            _FakePage(page_number=1, text_items=None, text="fallback page text"),
        ]
    )
    adapter = LiteParseOCRAdapter(
        backend="ocria-nano", parser_factory=lambda: _FakeParser(result_pages)
    )

    result = adapter.extract_text(content=b"%PDF-fake", mime_type="application/pdf")

    assert [page.page_number for page in result.pages] == [1, 2]
    assert result.pages[0].text == "fallback page text"
    assert result.pages[0].items == ()
    assert result.pages[1].text == ""
    assert result.pages[1].items == ()


def test_missing_liteparse_module_is_config_error(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setitem(sys.modules, "liteparse", None)
    # Construction is lazy: no import happens until extract_text.
    adapter = LiteParseOCRAdapter(backend="ocria-nano")

    with pytest.raises(ProviderConfigError, match=r"uv sync --extra liteparse"):
        adapter.extract_text(content=b"%PDF-fake", mime_type="application/pdf")


def test_factory_import_error_is_config_error() -> None:
    def bad_factory() -> Any:
        raise ImportError("no module named 'liteparse'")

    adapter = LiteParseOCRAdapter(backend="ocria-nano", parser_factory=bad_factory)

    with pytest.raises(ProviderConfigError, match=r"uv sync --extra liteparse"):
        adapter.extract_text(content=b"%PDF-fake", mime_type="application/pdf")


def test_unsupported_mime_is_config_error_and_parser_not_called() -> None:
    parser = _FakeParser(_FakeResult(pages=[_FakePage(page_number=1, text="x")]))
    adapter = LiteParseOCRAdapter(backend="ocria-nano", parser_factory=lambda: parser)

    with pytest.raises(ProviderConfigError, match="unsupported mime type"):
        adapter.extract_text(content=_SECRET.encode(), mime_type="text/plain")

    assert parser.calls == []


def test_parse_error_is_config_error_without_content_leak() -> None:
    parser = _FakeParser(error=RuntimeError(f"boom {_SECRET}"))
    adapter = LiteParseOCRAdapter(backend="ocria-nano", parser_factory=lambda: parser)

    with pytest.raises(ProviderConfigError) as excinfo:
        adapter.extract_text(content=_SECRET.encode(), mime_type="application/pdf")

    assert _SECRET not in str(excinfo.value)
    assert "boom" not in str(excinfo.value)


def test_tesseract_backend_without_binary_is_config_error(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(adapter_module.shutil, "which", lambda _name: None)
    parser = _FakeParser(_FakeResult(pages=[_FakePage(page_number=1, text="x")]))
    adapter = LiteParseOCRAdapter(backend="tesseract", parser_factory=lambda: parser)

    with pytest.raises(ProviderConfigError, match="tesseract binary not found"):
        adapter.extract_text(content=b"%PDF-fake", mime_type="application/pdf")

    assert parser.calls == []


def test_factory_selects_liteparse_lazily() -> None:
    settings = Settings(ocr_provider="liteparse", liteparse_backend="ocria-nano")

    provider = factory_module._ocr_provider_from_settings(settings)

    assert isinstance(provider, LiteParseOCRAdapter)
    assert provider.backend == "ocria-nano"


def test_factory_normalises_provider_spelling() -> None:
    settings = Settings().model_copy(update={"ocr_provider": " LiteParse "})

    provider = factory_module._ocr_provider_from_settings(settings)

    assert isinstance(provider, LiteParseOCRAdapter)


def test_factory_unknown_ocr_provider_is_config_error() -> None:
    settings = Settings().model_copy(update={"ocr_provider": "bogus"})

    with pytest.raises(ProviderConfigError, match="unknown OCR_PROVIDER"):
        factory_module._ocr_provider_from_settings(settings)


@pytest.mark.skipif(
    shutil.which("tesseract") is None or shutil.which("pdftoppm") is None,
    reason="tesseract/pdftoppm binaries not installed",
)
def test_factory_default_is_tesseract() -> None:
    provider = factory_module._ocr_provider_from_settings(Settings())

    assert isinstance(provider, TesseractOCRProvider)


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract binary not installed")
def test_real_liteparse_parse_generated_pdf() -> None:
    # Deviation from gold bytes: gold-v1 contents are 18-26 byte invalid-PDF
    # placeholders (see test_gold_placeholder_bytes...), so the real-parse
    # integration uses a generated valid born-digital PDF instead.
    pytest.importorskip("liteparse")
    content = _born_digital_pdf(
        [
            ["Acme Supplies", "Invoice INV-1001", "Total due: 118.00"],
            ["Second page line"],
        ]
    )
    adapter = LiteParseOCRAdapter(backend="tesseract")

    result = adapter.extract_text(content=content, mime_type="application/pdf")

    assert len(result.pages) >= 1
    assert result.pages[0].page_number == 1
    assert "Acme Supplies" in result.pages[0].text
    assert result.parser_name == "liteparse"
    assert result.parser_backend == "tesseract"
    assert result.parser_version not in (None, "", "unknown")
    assert result.output_sha256 is not None
    assert len(result.output_sha256) == 64
    assert all(char in "0123456789abcdef" for char in result.output_sha256)
    # The same bytes hash identically across independent adapter instances.
    again = LiteParseOCRAdapter(backend="tesseract").extract_text(
        content=content, mime_type="application/pdf"
    )
    assert again.output_sha256 == result.output_sha256
    assert hashlib.sha256(content).hexdigest() != result.output_sha256


@pytest.mark.skipif(shutil.which("tesseract") is None, reason="tesseract binary not installed")
def test_gold_placeholder_bytes_are_config_error() -> None:
    # gold-v1 currently stores invalid-PDF placeholders (18-26 bytes), not
    # parseable documents — the benchmark records this honestly per case.
    # If the corpus is replaced with real PDFs, this test must be revisited.
    pytest.importorskip("liteparse")
    from evals.dataset import load_dataset_document

    dataset_path = Path(__file__).resolve().parents[2] / "evals" / "datasets" / "gold-v1.json"
    case = load_dataset_document(dataset_path).cases[0]
    content = case.content
    assert content is not None

    with pytest.raises(ProviderConfigError, match="failed to parse"):
        LiteParseOCRAdapter(backend="tesseract").extract_text(
            content=content, mime_type=case.mime_type
        )
