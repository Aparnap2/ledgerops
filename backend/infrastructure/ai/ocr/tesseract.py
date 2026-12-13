"""Tesseract OCR adapter (T-2.4): image/PDF bytes to per-page evidenced text.

Synchronous and worker-side, matching :class:`OCRProvider`. Subprocesses are
invoked with an argument list (never a shell), a fixed ``timeout``, and all
scratch files live under a :class:`tempfile.TemporaryDirectory` that is
removed on exit — on success and on failure alike.

Failure taxonomy (see ``protocols``): a missing binary, an unsupported MIME
type, or a PDF producing no pages raises :class:`ProviderConfigError`
(permanent); a timeout or other ``OSError`` raises
:class:`ProviderUnavailable` (retryable); a non-zero exit raises
:class:`ProviderError`. Subprocess errors never leak bare
``OSError``/``TimeoutExpired`` from :mod:`subprocess`.
Page text is the subprocess stdout with trailing whitespace stripped;
internal line breaks from the source layout are preserved.
"""

import logging
import subprocess
import tempfile
from pathlib import Path

from backend.infrastructure.ai.protocols import (
    OCRPage,
    OCRResult,
    ProviderConfigError,
    ProviderError,
    ProviderUnavailable,
)

__all__ = [
    "TesseractOCRProvider",
    "tesseract_provider",
]

logger = logging.getLogger(__name__)

_IMAGE_SUFFIXES: dict[str, str] = {
    "image/png": ".png",
    "image/jpeg": ".jpg",
    "image/gif": ".gif",
}
_PDF_MIME = "application/pdf"
# Tesseract language codes whose human-readable name differs from the code.
_LANGUAGE_NAMES: dict[str, str] = {"eng": "english"}
_STDERR_DETAIL_LIMIT = 500


def _page_sort_key(path: Path) -> tuple[int, str]:
    """Numeric page suffix of a ``pdftoppm`` output file, so 2 sorts before 10."""
    suffix = path.stem.rsplit("-", 1)[-1]
    try:
        return int(suffix), path.name
    except ValueError:
        return 0, path.name


def _stderr_detail(stderr: str) -> str:
    """Bounded, stripped subprocess stderr for error messages (no payloads)."""
    return stderr.strip()[:_STDERR_DETAIL_LIMIT]


class TesseractOCRProvider:
    """OCR via the local ``tesseract`` binary (+ ``pdftoppm`` for PDFs).

    Args:
        binary: Path/name of the tesseract executable.
        lang: Tesseract language code passed as ``-l`` (default ``"eng"``).
        language: Human-readable language recorded on the result; defaults
            to ``"english"`` for ``lang="eng"``, otherwise to ``lang`` itself.
        psm: Tesseract page-segmentation mode (default 6: a uniform block
            of text, which suits invoice pages better than auto-segmentation).
        dpi: Rasterisation resolution for PDF pages via ``pdftoppm -r``.
        timeout: Per-subprocess timeout in seconds.
        pdftoppm_binary: Path/name of the ``pdftoppm`` executable.
    """

    def __init__(
        self,
        binary: str = "tesseract",
        *,
        lang: str = "eng",
        language: str | None = None,
        psm: int = 6,
        dpi: int = 200,
        timeout: int = 120,
        pdftoppm_binary: str = "pdftoppm",
    ) -> None:
        if not binary:
            raise ValueError("tesseract binary must not be empty")
        if not pdftoppm_binary:
            raise ValueError("pdftoppm binary must not be empty")
        if not lang:
            raise ValueError("tesseract language code must not be empty")
        if not 0 <= psm <= 13:
            raise ValueError(f"tesseract --psm must be in [0, 13], got {psm}")
        if dpi <= 0:
            raise ValueError(f"dpi must be positive, got {dpi}")
        if timeout <= 0:
            raise ValueError(f"timeout must be positive, got {timeout}")
        self._binary = binary
        self._lang = lang
        self._language = language if language is not None else _LANGUAGE_NAMES.get(lang, lang)
        self._psm = psm
        self._dpi = dpi
        self._timeout = timeout
        self._pdftoppm_binary = pdftoppm_binary

    def extract_text(self, *, content: bytes, mime_type: str) -> OCRResult:
        """Return per-page OCR text for image or PDF ``content`` bytes."""
        normalized = mime_type.split(";", 1)[0].strip().lower()
        suffix = _IMAGE_SUFFIXES.get(normalized)
        if suffix is not None:
            text = self._ocr_image_bytes(content, suffix=suffix)
            return OCRResult(
                pages=[OCRPage(page_number=1, text=text)],
                language=self._language,
            )
        if normalized == _PDF_MIME:
            return OCRResult(pages=self._ocr_pdf_bytes(content), language=self._language)
        raise ProviderConfigError(f"unsupported mime type for OCR: {mime_type!r}")

    def _ocr_image_bytes(self, content: bytes, *, suffix: str) -> str:
        with tempfile.TemporaryDirectory() as tmp:
            image_path = Path(tmp) / f"page{suffix}"
            image_path.write_bytes(content)
            return self._run_tesseract(image_path)

    def _ocr_pdf_bytes(self, content: bytes) -> list[OCRPage]:
        pages: list[OCRPage] = []
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            pdf_path = tmp_path / "document.pdf"
            pdf_path.write_bytes(content)
            prefix = tmp_path / "page"
            self._run_pdftoppm(pdf_path, prefix)
            image_paths = sorted(tmp_path.glob("page-*.png"), key=_page_sort_key)
            if not image_paths:
                raise ProviderConfigError("pdftoppm produced no page images for PDF content")
            for index, image_path in enumerate(image_paths, start=1):
                text = self._run_tesseract(image_path)
                pages.append(OCRPage(page_number=index, text=text))
        return pages

    def _run_tesseract(self, image_path: Path) -> str:
        command = [
            self._binary,
            str(image_path),
            "stdout",
            "-l",
            self._lang,
            "--psm",
            str(self._psm),
        ]
        try:
            # argv list, shell=False; binary is trusted config, document
            # bytes reach the child only via a temp file path.
            completed = subprocess.run(  # noqa: S603
                command,
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
            )
        except FileNotFoundError as exc:
            raise ProviderConfigError(f"tesseract binary not found: {self._binary}") from exc
        except subprocess.TimeoutExpired as exc:
            raise ProviderUnavailable(f"tesseract timed out after {self._timeout}s") from exc
        except OSError as exc:
            raise ProviderUnavailable(
                f"failed to execute tesseract ({self._binary}): {exc}"
            ) from exc
        if completed.returncode != 0:
            logger.warning("tesseract failed exit_code=%s", completed.returncode)
            detail = _stderr_detail(completed.stderr or "")
            message = f"tesseract failed with exit code {completed.returncode}"
            if detail:
                message = f"{message}: {detail}"
            raise ProviderError(message)
        return (completed.stdout or "").rstrip()

    def _run_pdftoppm(self, pdf_path: Path, prefix: Path) -> None:
        command = [
            self._pdftoppm_binary,
            "-png",
            "-r",
            str(self._dpi),
            str(pdf_path),
            str(prefix),
        ]
        try:
            # argv list, shell=False; binary is trusted config, document
            # bytes reach the child only via a temp file path.
            completed = subprocess.run(  # noqa: S603
                command,
                shell=False,
                check=False,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=self._timeout,
            )
        except FileNotFoundError as exc:
            raise ProviderConfigError(
                f"pdftoppm binary not found: {self._pdftoppm_binary}"
            ) from exc
        except subprocess.TimeoutExpired as exc:
            raise ProviderUnavailable(f"pdftoppm timed out after {self._timeout}s") from exc
        except OSError as exc:
            raise ProviderUnavailable(
                f"failed to execute pdftoppm ({self._pdftoppm_binary}): {exc}"
            ) from exc
        if completed.returncode != 0:
            logger.warning("pdftoppm failed exit_code=%s", completed.returncode)
            detail = _stderr_detail(completed.stderr or "")
            message = f"pdftoppm failed with exit code {completed.returncode}"
            if detail:
                message = f"{message}: {detail}"
            raise ProviderError(message)


def tesseract_provider(
    binary: str = "tesseract",
    *,
    lang: str = "eng",
    language: str | None = None,
    psm: int = 6,
    dpi: int = 200,
    timeout: int = 120,
    pdftoppm_binary: str = "pdftoppm",
) -> TesseractOCRProvider:
    """Build a default :class:`TesseractOCRProvider` (reads no settings/env)."""
    return TesseractOCRProvider(
        binary,
        lang=lang,
        language=language,
        psm=psm,
        dpi=dpi,
        timeout=timeout,
        pdftoppm_binary=pdftoppm_binary,
    )
