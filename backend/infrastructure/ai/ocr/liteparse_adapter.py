"""LiteParse OCR adapter (spike): image/PDF bytes to evidenced OCR text.

Opt-in only. The default OCR provider remains Tesseract; this adapter is
selected solely when ``OCR_PROVIDER=liteparse`` (see
``backend.infrastructure.ai.factory`` and ``docs/LITEPARSE_SPIKE.md``).

The ``liteparse`` package is an optional dependency
(``uv sync --extra liteparse``) and is imported lazily inside
:meth:`LiteParseOCRAdapter.extract_text` — never at import or construction
time — so stub/Tesseract deployments never require it (or its native
binary wheel) to be importable.

Failure taxonomy mirrors the Tesseract adapter (see ``protocols``): an
unsupported MIME type, a missing optional package, a missing ``tesseract``
binary for the ``tesseract`` backend, or unparseable/corrupt input all
raise :class:`ProviderConfigError` (permanent). Error messages never carry
document content.

Provenance: every successful result carries ``parser_name="liteparse"``,
the installed distribution version (``"unknown"`` when the distribution
metadata is unavailable — provenance must never fail a parse), and an
``output_sha256`` over the canonical parsed output. Coordinates in the
hash input are rounded to 2 decimal places so identical layout produced
by the native parser with sub-centipoint float jitter hashes identically
across runs; the hash guards against silent output drift across parser
versions/runs, it is not a byte identity claim about the source document.
"""

import hashlib
import importlib
import importlib.metadata
import json
import logging
import shutil
from collections.abc import Callable
from typing import Any, Literal, Protocol, cast

from backend.infrastructure.ai.protocols import (
    OCRPage,
    OCRResult,
    OCRTextItem,
    ProviderConfigError,
)

__all__ = ["LiteParseOCRAdapter"]

logger = logging.getLogger(__name__)

_PDF_MIME = "application/pdf"
_MISSING_PACKAGE_MESSAGE = (
    "liteparse is not installed; install the optional dependency (uv sync --extra liteparse)"
)
_BACKENDS: tuple[str, ...] = ("tesseract", "ocria-nano")


class _LiteParseLike(Protocol):
    """Structural shape of the objects this adapter drives."""

    def parse(self, content: bytes) -> Any:
        """Parse raw document bytes and return the parser result."""
        ...


def _field(item: Any, name: str, default: Any = None) -> Any:
    """Read ``name`` from a parser object or mapping, else ``default``."""
    if isinstance(item, dict):
        return item.get(name, default)
    return getattr(item, name, default)


def _as_float(value: object, default: float = 0.0) -> float:
    """Best-effort float coercion for parser coordinates."""
    if value is None or isinstance(value, bool):
        return default
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return default


def _as_confidence(value: object) -> float | None:
    """Coordinate confidence as float, or None when the parser omits it."""
    if value is None or isinstance(value, bool):
        return None
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None


def _package_version() -> str:
    """Installed ``liteparse`` distribution version, or ``"unknown"``."""
    try:
        return importlib.metadata.version("liteparse")
    except importlib.metadata.PackageNotFoundError:
        return "unknown"


def _output_sha256(pages: list[OCRPage]) -> str:
    """SHA-256 of the canonical parsed output (see module docstring)."""
    payload: list[dict[str, Any]] = [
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
        for page in pages
    ]
    canonical = json.dumps(
        payload, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def _page_number(page: Any, fallback: int) -> int:
    """Page number from ``page_number``/``page_num``, else the fallback."""
    raw = _field(page, "page_number", None)
    if raw is None:
        raw = _field(page, "page_num", None)
    if isinstance(raw, bool):
        return fallback
    try:
        return int(raw)
    except (TypeError, ValueError):
        return fallback


def _map_pages(result: Any) -> list[OCRPage]:
    """Map a LiteParse result onto protocol pages, defensively.

    Pages are sorted by page number and items by ``(y, x)`` reading order.
    A page without usable ``text_items`` falls back to its ``text``; a
    result with no pages at all falls back to a single page built from
    ``result.text`` when present. Empty pages are preserved.
    """
    raw_pages = _field(result, "pages", None)
    if not isinstance(raw_pages, (list, tuple)):
        text = _field(result, "text", None)
        if isinstance(text, str) and text:
            return [OCRPage(page_number=1, text=text, items=())]
        return []
    pages: list[OCRPage] = []
    for index, raw_page in enumerate(raw_pages, start=1):
        raw_items = _field(raw_page, "text_items", None)
        if raw_items is None:
            raw_items = _field(raw_page, "items", None)
        items: list[OCRTextItem] = []
        if isinstance(raw_items, (list, tuple)):
            for raw_item in raw_items:
                raw_text = _field(raw_item, "text", "")
                items.append(
                    OCRTextItem(
                        text=raw_text if isinstance(raw_text, str) else str(raw_text or ""),
                        x=_as_float(_field(raw_item, "x", 0.0)),
                        y=_as_float(_field(raw_item, "y", 0.0)),
                        width=_as_float(_field(raw_item, "width", 0.0)),
                        height=_as_float(_field(raw_item, "height", 0.0)),
                        confidence=_as_confidence(_field(raw_item, "confidence", None)),
                    )
                )
        items.sort(key=lambda item: (item.y, item.x))
        if items:
            text = "\n".join(item.text for item in items)
        else:
            raw_text = _field(raw_page, "text", "")
            text = raw_text if isinstance(raw_text, str) else str(raw_text or "")
        pages.append(
            OCRPage(
                page_number=_page_number(raw_page, index),
                text=text,
                items=tuple(items),
            )
        )
    pages.sort(key=lambda page: page.page_number)
    return pages


class LiteParseOCRAdapter:
    """OCR via the optional ``liteparse`` package.

    Args:
        backend: LiteParse OCR backend, ``"tesseract"`` (default; uses the
            local tesseract binary, no model pull) or ``"ocria-nano"``
            (may download/pull its model on first use — opt in explicitly).
        parser_factory: Test seam returning a parser-like object with a
            ``parse(bytes)`` method. When given, the real ``liteparse``
            import is skipped; a factory raising ``ImportError`` is
            reported like a missing package.

    Implements :class:`OCRProvider`. Construction performs no import and
    no binary/model check (both defer to :meth:`extract_text`).
    """

    backend: Literal["tesseract", "ocria-nano"]

    def __init__(
        self,
        backend: str = "tesseract",
        *,
        parser_factory: Callable[[], _LiteParseLike] | None = None,
    ) -> None:
        if backend not in _BACKENDS:
            raise ValueError(f"unknown liteparse backend: {backend!r}")
        self.backend = cast(Literal["tesseract", "ocria-nano"], backend)
        self._parser_factory = parser_factory

    def extract_text(self, *, content: bytes, mime_type: str) -> OCRResult:
        """Return per-page OCR text for PDF or image ``content`` bytes."""
        normalized = mime_type.split(";", 1)[0].strip().lower()
        if normalized != _PDF_MIME and not normalized.startswith("image/"):
            raise ProviderConfigError(f"unsupported mime type for OCR: {mime_type!r}")
        module: Any = None
        if self._parser_factory is None:
            module = self._import_liteparse()
        if self.backend == "tesseract" and shutil.which("tesseract") is None:
            raise ProviderConfigError("tesseract binary not found: tesseract")
        parser = self._build_parser(module)
        try:
            result = parser.parse(content)
            pages = _map_pages(result)
        except ProviderConfigError:
            raise
        except Exception:
            logger.warning("liteparse parse failed backend=%s", self.backend)
            raise ProviderConfigError("liteparse failed to parse document content") from None
        return OCRResult(
            pages=pages,
            parser_name="liteparse",
            parser_version=_package_version(),
            parser_backend=self.backend,
            output_sha256=_output_sha256(pages),
        )

    @staticmethod
    def _import_liteparse() -> Any:
        """Import the optional ``liteparse`` package or raise config error."""
        try:
            module: Any = importlib.import_module("liteparse")
        except ImportError:
            raise ProviderConfigError(_MISSING_PACKAGE_MESSAGE) from None
        return module

    def _build_parser(self, module: Any) -> _LiteParseLike:
        """Build the parser from the injected factory or imported module."""
        if self._parser_factory is not None:
            try:
                return self._parser_factory()
            except ImportError:
                raise ProviderConfigError(_MISSING_PACKAGE_MESSAGE) from None
        parser_class = module.LiteParse
        try:
            parser: _LiteParseLike = parser_class(
                ocr_enabled=True,
                ocr_backend=self.backend,
                output_format="json",
                quiet=True,
                num_workers=1,
            )
        except ImportError:
            raise ProviderConfigError(_MISSING_PACKAGE_MESSAGE) from None
        except Exception:
            logger.warning("liteparse initialization failed backend=%s", self.backend)
            raise ProviderConfigError("liteparse failed to initialize") from None
        return parser
