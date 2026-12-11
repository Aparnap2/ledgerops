"""AI provider infrastructure: extraction protocols and the stub (T-2.3)."""

from backend.infrastructure.ai.ocr.tesseract import (
    TesseractOCRProvider,
    tesseract_provider,
)
from backend.infrastructure.ai.protocols import (
    ClassificationResult,
    DocumentExtractor,
    ExtractionOutput,
    OCRPage,
    OCRProvider,
    OCRResult,
    ProviderError,
    ProviderOutputError,
)
from backend.infrastructure.ai.stub import (
    StubExtractor,
    extractor_from_settings,
    load_stub_extractor,
)

__all__ = [
    "ClassificationResult",
    "DocumentExtractor",
    "ExtractionOutput",
    "OCRPage",
    "OCRProvider",
    "OCRResult",
    "ProviderError",
    "ProviderOutputError",
    "StubExtractor",
    "TesseractOCRProvider",
    "extractor_from_settings",
    "load_stub_extractor",
    "tesseract_provider",
]
