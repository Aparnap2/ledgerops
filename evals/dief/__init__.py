"""Document Intelligence Evaluation Framework (DIEF).

Stage-by-stage evaluation of the transformation chain Source -> Parsing ->
OCR -> Layout -> Normalization -> Extraction -> Validation -> Human
intervention. See ``docs/DOCUMENT_INTELLIGENCE_EVALUATION.md`` for purpose,
corpus format, report schema, and current evidence limits.

Import-light like the parent ``evals`` package: importing this package does
not pull in backend provider dependencies (see ``evals.dief.models``).
"""

from evals.dief.models import FRAMEWORK_VERSION, StageRecord

__all__ = ["FRAMEWORK_VERSION", "StageRecord"]
