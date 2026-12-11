"""Immutable document correction use case (T-4.2)."""

from backend.application.use_cases.corrections.service import (
    CORRECTABLE_FIELDS,
    coerce_correction_value,
    create_correction,
)

__all__ = [
    "CORRECTABLE_FIELDS",
    "coerce_correction_value",
    "create_correction",
]
