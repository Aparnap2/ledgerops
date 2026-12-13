"""DIEF corpus loader: ``manifest.json`` plus the files it pins by SHA-256.

Corpus directory layout::

    <corpus>/
        manifest.json
        <file> ...            # paths are relative to the corpus directory

``manifest.json`` shape::

    {"version": 1,
     "cases": [{"id": "case-1", "file": "case-1.pdf",
                "sha256": "<64 lowercase hex>",
                "source_kind": "synthetic-rendered" | "real-scan" | "real-born-digital",
                "gold": {"document_type": "PURCHASE_INVOICE" | null,
                         "critical": {"invoice_number": "INV-1001", ...},
                         "evidence": [{"field": "invoice_number", "page": 1,
                                       "source_text": "Invoice INV-1001"}]},
                "provenance": {"source": "...", "permission_basis": "..."}}]}

An optional per-case ``"provenance"`` object (string keys and values, e.g.
``source`` / ``permission_basis`` / ``redaction_status`` written by
``scripts/intake_corpus.py``) is passed through to
:class:`CorpusCase` additively; cases without it load with an empty dict.

An optional top-level ``"generation_log": ["..."]`` records how a generated
(synthetic) corpus was produced; the synthetic generator writes it and the
loader tolerates (and exposes) it. The loader is strict — unknown or missing
keys, duplicate ids, a ``sha256`` that does not match the file bytes, an
unknown ``source_kind``, or a non-string critical value all raise
:class:`CorpusError`, which the runner CLI maps to exit code 2. ``OSError``
for a missing manifest or case file is likewise wrapped in
:class:`CorpusError` so callers have exactly one failure type.
"""

import hashlib
import json
import re
from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any

__all__ = [
    "Corpus",
    "CorpusCase",
    "CorpusError",
    "EvidenceExpectation",
    "GoldLabels",
    "SourceKind",
    "load_corpus",
]

_SHA256_RE: re.Pattern[str] = re.compile(r"^[0-9a-f]{64}$")

_TOP_LEVEL_KEYS: frozenset[str] = frozenset({"version", "cases", "generation_log"})
_CASE_KEYS: frozenset[str] = frozenset(
    {"id", "file", "sha256", "source_kind", "gold", "provenance", "split"}
)
_CASE_REQUIRED_KEYS: frozenset[str] = frozenset({"id", "file", "sha256", "source_kind", "gold"})
_GOLD_KEYS: frozenset[str] = frozenset({"document_type", "critical", "evidence"})
_EVIDENCE_KEYS: frozenset[str] = frozenset({"field", "page", "source_text"})


class CorpusError(ValueError):
    """Raised when a corpus directory does not conform to the DIEF format."""


class SourceKind(StrEnum):
    """Provenance of a corpus document.

    ``real-*`` kinds are reserved for the representative real-document corpus
    that does not exist yet; synthetic plumbing samples must use
    ``synthetic-rendered`` so reports can never over-claim.
    """

    SYNTHETIC_RENDERED = "synthetic-rendered"
    REAL_SCAN = "real-scan"
    REAL_BORN_DIGITAL = "real-born-digital"


@dataclass(frozen=True)
class EvidenceExpectation:
    """One gold evidence item: ``source_text`` must appear on ``page``."""

    field: str
    page: int
    source_text: str


@dataclass(frozen=True)
class GoldLabels:
    """Gold labels for one case: type, critical fields, expected evidence."""

    document_type: str | None = None
    critical: dict[str, str] = field(default_factory=dict)
    evidence: tuple[EvidenceExpectation, ...] = ()


@dataclass(frozen=True)
class CorpusCase:
    """One corpus case: identity, pinning digest, provenance, and gold.

    ``provenance`` is the optional additive manifest passthrough (string
    metadata such as source organisation, permission basis, and redaction
    status); it defaults to empty for cases written before it existed.
    """

    id: str
    file: str
    sha256: str
    source_kind: SourceKind
    gold: GoldLabels
    path: Path
    provenance: dict[str, str] = field(default_factory=dict)
    split: str | None = None

    @property
    def has_real_document(self) -> bool:
        """True when this case is a real document (not synthetic plumbing)."""
        return self.source_kind.value.startswith("real-")


@dataclass(frozen=True)
class Corpus:
    """A loaded corpus: manifest version, cases in file order, log lines."""

    version: int
    cases: tuple[CorpusCase, ...]
    directory: Path
    generation_log: tuple[str, ...] = ()

    @property
    def corpus_has_real_documents(self) -> bool:
        """True when any case is a real document (``source_kind`` ``real-*``)."""
        return any(case.has_real_document for case in self.cases)


def _require_object(value: object, *, context: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise CorpusError(f"{context} must be a JSON object")
    return value


def _reject_unknown_or_missing(
    obj: dict[str, Any],
    *,
    allowed: frozenset[str],
    context: str,
    required: frozenset[str] | None = None,
) -> None:
    unknown = sorted(set(obj) - allowed)
    if unknown:
        raise CorpusError(f"{context} has unknown keys: {', '.join(unknown)}")
    missing = sorted((required if required is not None else allowed) - set(obj))
    if missing:
        raise CorpusError(f"{context} is missing required keys: {', '.join(missing)}")


def _require_non_empty_str(value: object, *, context: str) -> str:
    if not isinstance(value, str) or not value:
        raise CorpusError(f"{context} must be a non-empty string")
    return value


def _parse_gold(raw: object, *, context: str) -> GoldLabels:
    obj = _require_object(raw, context=context)
    _reject_unknown_or_missing(obj, allowed=_GOLD_KEYS, context=context)

    document_type_raw = obj["document_type"]
    if document_type_raw is not None and not isinstance(document_type_raw, str):
        raise CorpusError(f"{context}.document_type must be a string or null")
    document_type: str | None = document_type_raw

    critical_raw = _require_object(obj["critical"], context=f"{context}.critical")
    critical: dict[str, str] = {}
    for field_name, value in critical_raw.items():
        if not isinstance(field_name, str) or not field_name:
            raise CorpusError(f"{context}.critical has a non-string or empty field name")
        if not isinstance(value, str):
            raise CorpusError(
                f"{context}.critical.{field_name} must be a string, got {type(value).__name__}"
            )
        critical[field_name] = value

    evidence_raw = obj["evidence"]
    if not isinstance(evidence_raw, list):
        raise CorpusError(f"{context}.evidence must be an array")
    evidence: list[EvidenceExpectation] = []
    for index, item_raw in enumerate(evidence_raw):
        item_context = f"{context}.evidence[{index}]"
        item = _require_object(item_raw, context=item_context)
        _reject_unknown_or_missing(item, allowed=_EVIDENCE_KEYS, context=item_context)
        page_raw = item["page"]
        if isinstance(page_raw, bool) or not isinstance(page_raw, int) or page_raw < 1:
            raise CorpusError(f"{item_context}.page must be a positive integer")
        evidence.append(
            EvidenceExpectation(
                field=_require_non_empty_str(item["field"], context=f"{item_context}.field"),
                page=page_raw,
                source_text=_require_non_empty_str(
                    item["source_text"], context=f"{item_context}.source_text"
                ),
            )
        )
    return GoldLabels(document_type=document_type, critical=critical, evidence=tuple(evidence))


def _parse_provenance(raw: object, *, context: str) -> dict[str, str]:
    """Validate the optional provenance passthrough: a string->string object."""
    obj = _require_object(raw, context=context)
    provenance: dict[str, str] = {}
    for key, value in obj.items():
        if not isinstance(key, str) or not key:
            raise CorpusError(f"{context} has a non-string or empty key")
        if not isinstance(value, str):
            raise CorpusError(f"{context}.{key} must be a string, got {type(value).__name__}")
        provenance[key] = value
    return provenance


def _resolve_case_path(directory: Path, *, filename: str, case_id: str) -> Path:
    """Resolve a case file inside the corpus directory (no escape)."""
    candidate = (directory / filename).resolve()
    root = directory.resolve()
    if candidate != root and root not in candidate.parents:
        raise CorpusError(f"case {case_id!r}: file {filename!r} escapes the corpus directory")
    return candidate


def _parse_case(raw: object, *, index: int, directory: Path) -> CorpusCase:
    context = f"cases[{index}]"
    obj = _require_object(raw, context=context)
    _reject_unknown_or_missing(
        obj, allowed=_CASE_KEYS, required=_CASE_REQUIRED_KEYS, context=context
    )

    case_id = _require_non_empty_str(obj["id"], context=f"{context}.id")
    filename = _require_non_empty_str(obj["file"], context=f"{context}.file")
    sha256 = _require_non_empty_str(obj["sha256"], context=f"{context}.sha256")
    if not _SHA256_RE.fullmatch(sha256):
        raise CorpusError(f"case {case_id!r}: sha256 must be 64 lowercase hex characters")

    kind_raw = obj["source_kind"]
    if not isinstance(kind_raw, str):
        raise CorpusError(f"case {case_id!r}: source_kind must be a string")
    try:
        source_kind = SourceKind(kind_raw)
    except ValueError as exc:
        raise CorpusError(f"case {case_id!r}: unknown source_kind {kind_raw!r}") from exc

    gold = _parse_gold(obj["gold"], context=f"case {case_id!r} gold")

    provenance: dict[str, str] = {}
    if "provenance" in obj:
        provenance = _parse_provenance(obj["provenance"], context=f"case {case_id!r} provenance")

    split: str | None = None
    if "split" in obj:
        raw_split = obj["split"]
        if raw_split not in ("dev", "heldout"):
            raise CorpusError(
                f"case {case_id!r}: split must be 'dev' or 'heldout', got {raw_split!r}"
            )
        split = str(raw_split)

    path = _resolve_case_path(directory, filename=filename, case_id=case_id)
    try:
        content = path.read_bytes()
    except OSError as exc:
        raise CorpusError(f"case {case_id!r}: cannot read file {filename!r}: {exc}") from exc
    actual = hashlib.sha256(content).hexdigest()
    if actual != sha256:
        raise CorpusError(
            f"case {case_id!r}: sha256 mismatch for {filename!r} "
            f"(manifest {sha256}, actual {actual})"
        )

    return CorpusCase(
        id=case_id,
        file=filename,
        sha256=sha256,
        source_kind=source_kind,
        gold=gold,
        path=path,
        provenance=provenance,
        split=split,
    )


def load_corpus(directory: str | Path) -> Corpus:
    """Load and strictly validate the corpus at ``directory``.

    Raises :class:`CorpusError` on every format violation (including a
    missing/unreadable manifest or case file).
    """
    root = Path(directory)
    manifest_path = root / "manifest.json"
    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CorpusError(f"cannot read corpus manifest {manifest_path}: {exc}") from exc
    try:
        raw: Any = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise CorpusError(f"corpus manifest {manifest_path} is not valid JSON: {exc}") from exc

    obj = _require_object(raw, context="corpus manifest")
    _reject_unknown_or_missing(
        obj,
        allowed=_TOP_LEVEL_KEYS,
        context="corpus manifest",
        required=frozenset({"version", "cases"}),
    )

    version_raw = obj["version"]
    if isinstance(version_raw, bool) or not isinstance(version_raw, int) or version_raw != 1:
        raise CorpusError("corpus manifest version must be the integer 1")

    generation_log: tuple[str, ...] = ()
    if "generation_log" in obj:
        log_raw = obj["generation_log"]
        if not isinstance(log_raw, list) or not all(isinstance(x, str) for x in log_raw):
            raise CorpusError("corpus manifest generation_log must be an array of strings")
        generation_log = tuple(log_raw)

    cases_raw = obj["cases"]
    if not isinstance(cases_raw, list) or not cases_raw:
        raise CorpusError("corpus manifest cases must be a non-empty array")

    cases = tuple(
        _parse_case(raw_case, index=i, directory=root) for i, raw_case in enumerate(cases_raw)
    )
    seen_ids: set[str] = set()
    for case in cases:
        if case.id in seen_ids:
            raise CorpusError(f"duplicate case id {case.id!r}")
        seen_ids.add(case.id)

    return Corpus(
        version=version_raw,
        cases=cases,
        directory=root,
        generation_log=generation_log,
    )
