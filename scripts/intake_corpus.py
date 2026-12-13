"""Intake one real document into a DIEF corpus with provenance.

Usage::

    uv run python -m scripts.intake_corpus \\
        --corpus DIR --file PATH --id ID \\
        --source-kind real-scan|real-born-digital \\
        --gold GOLD_JSON_FILE --source TEXT --permission-basis TEXT \\
        [--redaction-status TEXT]

Copies ``--file`` into the corpus directory (refusing when the destination
already exists with different bytes), computes its SHA-256, appends a case
carrying the gold labels and provenance metadata (``source``,
``permission_basis``, optional ``redaction_status``) to ``manifest.json``
(creating the manifest when the corpus is new), and validates the result
with the corpus loader before the intake is allowed to stand: on validation
failure the manifest write and any copied file are rolled back, so an
invalid intake never persists. An existing case ``id`` is never overwritten.
On success the appended manifest entry is printed to stdout as JSON. Exit
code 0 means the entry was intaken; 2 means the intake was refused.
"""

import argparse
import hashlib
import json
import shutil
import sys
from contextlib import suppress
from pathlib import Path
from typing import Any, cast

from evals.dief.corpus import CorpusError, load_corpus

__all__ = ["IntakeError", "intake_case", "main"]

_HASH_CHUNK_BYTES = 1024 * 1024


class IntakeError(Exception):
    """The intake was refused; no corpus state was (or remains) changed."""


def _sha256_file(path: Path) -> str:
    """SHA-256 hex digest of a file, read in chunks."""
    digest = hashlib.sha256()
    try:
        with path.open("rb") as handle:
            while chunk := handle.read(_HASH_CHUNK_BYTES):
                digest.update(chunk)
    except OSError as exc:
        raise IntakeError(f"cannot read {path}: {exc}") from exc
    return digest.hexdigest()


def _load_json_object(path: Path, *, context: str) -> dict[str, Any]:
    """Load a JSON file that must contain a single object."""
    try:
        text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise IntakeError(f"cannot read {context} {path}: {exc}") from exc
    try:
        parsed: Any = json.loads(text)
    except json.JSONDecodeError as exc:
        raise IntakeError(f"{context} {path} is not valid JSON: {exc}") from exc
    if not isinstance(parsed, dict):
        raise IntakeError(f"{context} {path} must contain a JSON object")
    return cast(dict[str, Any], parsed)


def intake_case(
    *,
    corpus_dir: Path,
    source_file: Path,
    case_id: str,
    source_kind: str,
    gold_file: Path,
    source: str,
    permission_basis: str,
    redaction_status: str | None = None,
) -> dict[str, Any]:
    """Append one real document case to the corpus at ``corpus_dir``.

    Returns the appended manifest entry. Raises :class:`IntakeError` (with
    no corpus state changed) when the id already exists, the destination
    file exists with different bytes, the inputs are unreadable, or the
    resulting corpus fails loader validation.
    """
    if not case_id:
        raise IntakeError("--id must be non-empty")
    if not source.strip():
        raise IntakeError("--source must be non-empty")
    if not permission_basis.strip():
        raise IntakeError("--permission-basis must be non-empty")
    if not source_file.is_file():
        raise IntakeError(f"source file not found: {source_file}")

    sha256 = _sha256_file(source_file)
    gold = _load_json_object(gold_file, context="gold file")

    destination_name = source_file.name
    if not destination_name:
        raise IntakeError(f"source file has no filename: {source_file}")
    destination_path = corpus_dir / destination_name

    try:
        corpus_dir.mkdir(parents=True, exist_ok=True)
    except OSError as exc:
        raise IntakeError(f"cannot create corpus directory {corpus_dir}: {exc}") from exc

    manifest_path = corpus_dir / "manifest.json"
    manifest_exists = manifest_path.is_file()
    original_manifest_text: str | None = None
    manifest: dict[str, Any]
    if manifest_exists:
        try:
            load_corpus(corpus_dir)
            original_manifest_text = manifest_path.read_text(encoding="utf-8")
        except (CorpusError, OSError) as exc:
            raise IntakeError(f"existing corpus at {corpus_dir} is invalid: {exc}") from exc
        manifest = _load_json_object(manifest_path, context="existing manifest")
    else:
        manifest = {"version": 1, "cases": []}

    cases_raw = manifest.get("cases")
    if not isinstance(cases_raw, list):
        raise IntakeError("existing manifest cases must be an array")
    for existing_case in cases_raw:
        if isinstance(existing_case, dict) and existing_case.get("id") == case_id:
            raise IntakeError(f"case id {case_id!r} already exists in {corpus_dir}")

    destination_exists = destination_path.exists()
    if destination_exists and _sha256_file(destination_path) != sha256:
        raise IntakeError(
            f"destination {destination_path} already exists with a different sha256; "
            "refusing to overwrite"
        )

    provenance: dict[str, str] = {"source": source, "permission_basis": permission_basis}
    if redaction_status is not None:
        provenance["redaction_status"] = redaction_status
    entry: dict[str, Any] = {
        "id": case_id,
        "file": destination_name,
        "sha256": sha256,
        "source_kind": source_kind,
        "gold": gold,
        "provenance": provenance,
    }

    copied_new_file = False
    try:
        if not destination_exists:
            shutil.copyfile(source_file, destination_path)
            copied_new_file = True
    except OSError as exc:
        if not destination_exists:
            with suppress(OSError):
                destination_path.unlink(missing_ok=True)
        raise IntakeError(f"cannot copy {source_file} into {corpus_dir}: {exc}") from exc

    cases_raw.append(entry)
    try:
        manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
        load_corpus(corpus_dir)
    except (CorpusError, OSError) as exc:
        with suppress(OSError):
            if original_manifest_text is None:
                manifest_path.unlink(missing_ok=True)
            else:
                manifest_path.write_text(original_manifest_text, encoding="utf-8")
        if copied_new_file:
            with suppress(OSError):
                destination_path.unlink(missing_ok=True)
        raise IntakeError(f"corpus validation failed; intake rolled back: {exc}") from exc

    return entry


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 on intake, 2 when the intake is refused."""
    parser = argparse.ArgumentParser(
        prog="python -m scripts.intake_corpus",
        description="Intake one real document into a DIEF corpus with provenance.",
    )
    parser.add_argument("--corpus", required=True, type=Path, help="corpus directory")
    parser.add_argument("--file", required=True, type=Path, help="document file to intake")
    parser.add_argument("--id", required=True, help="new corpus case id (must not exist)")
    parser.add_argument(
        "--source-kind",
        required=True,
        choices=["real-scan", "real-born-digital"],
        help="provenance kind of the document",
    )
    parser.add_argument(
        "--gold",
        required=True,
        type=Path,
        help="JSON file with the gold labels object for this case",
    )
    parser.add_argument("--source", required=True, help="source organisation / origin")
    parser.add_argument(
        "--permission-basis", required=True, help="basis for permission to store the document"
    )
    parser.add_argument(
        "--redaction-status",
        default=None,
        help="PII/redaction status (optional)",
    )
    args = parser.parse_args(argv)

    try:
        entry = intake_case(
            corpus_dir=args.corpus,
            source_file=args.file,
            case_id=args.id,
            source_kind=args.source_kind,
            gold_file=args.gold,
            source=args.source,
            permission_basis=args.permission_basis,
            redaction_status=args.redaction_status,
        )
    except IntakeError as exc:
        sys.stderr.write(f"error: {exc}\n")
        return 2

    sys.stdout.write(json.dumps(entry, indent=2) + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
