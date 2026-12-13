"""Duplicate-candidate detection (T-3.3): pure scoring, no I/O.

Stands alone from the validation engine (T-3.1): the engine consumes
candidates from :func:`find_duplicate_candidates` via
:func:`to_rule_evidence` for rule VAL-009. A candidate is only ever a
flag for human review — nothing is deleted or rejected here.
"""

from backend.validation.duplicates.scoring import (
    DUPLICATE_SCORE_THRESHOLD,
    DuplicateCandidate,
    DuplicateSubject,
    find_duplicate_candidates,
    to_rule_evidence,
)

__all__ = [
    "DUPLICATE_SCORE_THRESHOLD",
    "DuplicateCandidate",
    "DuplicateSubject",
    "find_duplicate_candidates",
    "to_rule_evidence",
]
