"""Tesseract OCR adapter (T-2.4): image + multi-page PDF page evidence.

Fixtures are generated in-test with no new dependencies: a hand-built
two-page PDF (correct xref offsets computed below), rasterised with
``pdftoppm`` at the same 200 dpi the adapter uses. Assertions are loose
substring checks on distinctive words — OCR is deterministic at this size
and resolution, but exact-string equality would be brittle across
tesseract builds.
"""

import shutil
import subprocess

import pytest

from backend.infrastructure.ai import OCRProvider, ProviderError, TesseractOCRProvider

pytestmark = pytest.mark.integration


def _content_stream(text: str) -> bytes:
    escaped = text.replace("\\", r"\\").replace("(", r"\(").replace(")", r"\)")
    stream = f"BT /F1 28 Tf 72 700 Td ({escaped}) Tj ET\n".encode("ascii")
    header = f"<< /Length {len(stream)} >>\nstream\n".encode("ascii")
    return header + stream + b"endstream"


def _build_two_page_pdf() -> bytes:
    """Minimal valid PDF: Helvetica 'Invoice 12345' (p1), 'Total 11800' (p2)."""
    objects: list[bytes] = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [3 0 R 5 0 R] /Count 2 >>",
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R "
        b"/Resources << /Font << /F1 7 0 R >> >> >>",
        _content_stream("Invoice 12345"),
        b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 6 0 R "
        b"/Resources << /Font << /F1 7 0 R >> >> >>",
        _content_stream("Total 11800"),
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>",
    ]
    buffer = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, body in enumerate(objects, start=1):
        offsets.append(len(buffer))
        buffer += f"{number} 0 obj\n".encode("ascii")
        buffer += body + b"\nendobj\n"
    xref_offset = len(buffer)
    size = len(objects) + 1
    buffer += f"xref\n0 {size}\n".encode("ascii")
    buffer += b"0000000000 65535 f \n"
    for offset in offsets:
        buffer += f"{offset:010d} 00000 n \n".encode("ascii")
    trailer = f"<< /Size {size} /Root 1 0 R >>"
    buffer += f"trailer\n{trailer}\nstartxref\n{xref_offset}\n%%EOF\n".encode("ascii")
    return bytes(buffer)


@pytest.fixture(scope="module")
def pdf_bytes() -> bytes:
    return _build_two_page_pdf()


@pytest.fixture(scope="module")
def provider() -> TesseractOCRProvider:
    if shutil.which("tesseract") is None or shutil.which("pdftoppm") is None:
        pytest.skip("tesseract and pdftoppm binaries are required for OCR tests")
    return TesseractOCRProvider()


@pytest.fixture(scope="module")
def page_one_png(pdf_bytes: bytes, tmp_path_factory: pytest.TempPathFactory) -> bytes:
    pdftoppm = shutil.which("pdftoppm")
    if pdftoppm is None:
        pytest.skip("pdftoppm binary is required for OCR tests")
    tmp_path = tmp_path_factory.mktemp("ocr-fixture")
    pdf_path = tmp_path / "input.pdf"
    pdf_path.write_bytes(pdf_bytes)
    prefix = tmp_path / "page"
    subprocess.run(  # noqa: S603 -- argv list, shell=False, test-local paths
        [pdftoppm, "-png", "-r", "200", "-f", "1", "-l", "1", str(pdf_path), str(prefix)],
        shell=False,
        check=True,
        capture_output=True,
        timeout=60,
    )
    images = sorted(tmp_path.glob("page-*.png"))
    assert len(images) == 1
    return images[0].read_bytes()


def test_provider_satisfies_ocr_protocol() -> None:
    provider = TesseractOCRProvider()
    assert isinstance(provider, OCRProvider)


def test_image_ocr_extracts_text(provider: TesseractOCRProvider, page_one_png: bytes) -> None:
    result = provider.extract_text(content=page_one_png, mime_type="image/png")

    assert len(result.pages) == 1
    assert result.pages[0].page_number == 1
    assert "invoice" in result.pages[0].text.lower()
    assert result.language == "english"


def test_pdf_ocr_preserves_page_numbers(provider: TesseractOCRProvider, pdf_bytes: bytes) -> None:
    result = provider.extract_text(content=pdf_bytes, mime_type="application/pdf")

    assert [page.page_number for page in result.pages] == [1, 2]
    assert "invoice" in result.pages[0].text.lower()
    page_two_text = result.pages[1].text
    assert "118" in page_two_text or "total" in page_two_text.lower()


def test_unsupported_mime_raises_provider_error(provider: TesseractOCRProvider) -> None:
    with pytest.raises(ProviderError):
        provider.extract_text(content=b"PK\x03\x04not-a-zip", mime_type="application/zip")


def test_missing_tesseract_binary_raises_provider_error(page_one_png: bytes) -> None:
    missing = TesseractOCRProvider(binary="tesseract-missing-ledgerops-test")
    with pytest.raises(ProviderError):
        missing.extract_text(content=page_one_png, mime_type="image/png")


def test_missing_pdftoppm_binary_raises_provider_error(pdf_bytes: bytes) -> None:
    missing = TesseractOCRProvider(pdftoppm_binary="pdftoppm-missing-ledgerops-test")
    with pytest.raises(ProviderError):
        missing.extract_text(content=pdf_bytes, mime_type="application/pdf")
