"""Stage-record models for the Document Intelligence Evaluation Framework.

A :class:`StageRecord` is the unit of evidence for one transformation stage
of one corpus case: what went in (``input_sha256``), what came out
(``output_sha256``), which exact transformation produced it
(``transformation_version``), how long it took, and — when the stage failed —
the failure class mapped from the provider error taxonomy. Metrics are
stage-specific free-form dictionaries (page counts, evidence rates, per-field
matches, ...); the runner documents each shape where it builds the record.

This module is stdlib-only so importing ``evals.dief`` stays import-light,
mirroring ``evals/__init__.py``.
"""

from dataclasses import dataclass, field
from typing import Any, Literal

__all__ = [
    "ERROR_CLASSES",
    "FRAMEWORK_VERSION",
    "STAGES",
    "ErrorClass",
    "StageRecord",
    "StageStatus",
]

FRAMEWORK_VERSION = "dief/v1"
"""Version stamped on every DIEF report (``framework_version``)."""

ErrorClass = Literal["config", "output", "transient", "unknown"]
"""Failure classes: ProviderConfigError/ProviderOutputError/ProviderUnavailable|RateLimited/other."""

ERROR_CLASSES: tuple[ErrorClass, ...] = ("config", "output", "transient", "unknown")
"""All failure classes, in report order."""

StageStatus = Literal["ok", "error", "skipped", "unavailable"]
"""Stage outcome: ran clean, ran and failed, not run, or requested-but-absent."""

STAGES: tuple[str, ...] = (
    "ingest",
    "parse",
    "ocr",
    "layout",
    "normalization",
    "evidence",
    "extraction",
    "validation",
    "human_intervention",
)
"""Stage names in pipeline order (parser-specific stages carry a ``:<parser>`` suffix)."""


@dataclass(frozen=True)
class StageRecord:
    """Evidence for one stage of one case (see module docstring).

    ``error_class``/``error`` are ``None`` unless ``status == "error"``;
    skipped and unavailable stages carry their reason in
    ``metrics["reason"]`` instead, so "did not run" is never conflated with
    "ran and failed".
    """

    stage: str
    status: StageStatus = "ok"
    input_sha256: str | None = None
    output_sha256: str | None = None
    transformation_version: str | None = None
    latency_ms: int | None = None
    error_class: ErrorClass | None = None
    error: str | None = None
    metrics: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """JSON-ready rendering with every field present (nulls explicit)."""
        return {
            "stage": self.stage,
            "status": self.status,
            "input_sha256": self.input_sha256,
            "output_sha256": self.output_sha256,
            "transformation_version": self.transformation_version,
            "latency_ms": self.latency_ms,
            "error_class": self.error_class,
            "error": self.error,
            "metrics": self.metrics,
        }
