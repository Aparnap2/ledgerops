"""Local OCR adapters (T-2.4). Result types live in ``protocols``."""

from backend.infrastructure.ai.ocr.tesseract import (
    TesseractOCRProvider,
    tesseract_provider,
)

__all__ = [
    "TesseractOCRProvider",
    "tesseract_provider",
]
