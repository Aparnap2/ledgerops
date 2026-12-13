"""LiteParse spike benchmark: Tesseract vs LiteParse on synthetic samples.

Usage::

    uv run python scripts/benchmark_parsers.py [--output report.json] [--ocria]

Compares the existing Tesseract adapter with the opt-in LiteParse adapter
(tesseract backend; ``ocria-nano`` only with ``--ocria``, which may pull a
model over the network — captured as a per-sample error when it fails).
Samples are the gold-v1 case contents (which are currently tiny invalid-PDF
placeholders, recorded honestly as errors), a handcrafted born-digital
two-page PDF, and — only when Pillow is available — a rendered PNG of text
lines. This is plumbing/layout evidence on synthetic samples only, NOT
invoice-accuracy evidence.

Exit code is 0 when a report is produced, even when a parser errors on a
sample (the error is recorded in the JSON); 2 when the report cannot be
written.
"""

import argparse
import hashlib
import io
import json
import sys
import time
from pathlib import Path
from typing import Any

# ``python scripts/benchmark_parsers.py`` puts scripts/ (not the repo root)
# on sys.path; add the root so backend/evals imports resolve either way.
_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))

from evals.dataset import load_dataset_document  # noqa: E402

from backend.infrastructure.ai.ocr.liteparse_adapter import LiteParseOCRAdapter  # noqa: E402
from backend.infrastructure.ai.ocr.tesseract import TesseractOCRProvider  # noqa: E402
from backend.infrastructure.ai.protocols import OCRProvider  # noqa: E402

__all__ = ["main"]
_GOLD_DATASET = _REPO_ROOT / "evals" / "datasets" / "gold-v1.json"
_NEEDLES: tuple[str, ...] = ("Acme Supplies", "INV-1001", "118.00", "2026-12-01")


def _born_digital_pdf(pages_lines: list[list[str]]) -> bytes:
    """Handcraft a minimal valid multi-page PDF with Helvetica text lines."""
    objs: list[bytes] = [b"<< /Type /Catalog /Pages 2 0 R >>"]
    kids = b" ".join(b"%d 0 R" % (3 + i * 2) for i in range(len(pages_lines)))
    objs.append(b"<< /Type /Pages /Kids [" + kids + b"] /Count %d >>" % len(pages_lines))
    font_obj = 3 + len(pages_lines) * 2
    for lines in pages_lines:
        stream_lines = ["BT /F1 16 Tf 72 700 Td 24 TL"]
        for index, line in enumerate(lines):
            escaped = line.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            if index:
                stream_lines.append("T*")
            stream_lines.append(f"({escaped}) Tj")
        stream_lines.append("ET")
        stream = "\n".join(stream_lines).encode()
        contents_obj = len(objs) + 2
        objs.append(
            b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents %d 0 R "
            b"/Resources << /Font << /F1 %d 0 R >> >> >>" % (contents_obj, font_obj)
        )
        objs.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    objs.append(
        b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>"
    )
    out = bytearray(b"%PDF-1.4\n")
    offsets: list[int] = []
    for number, obj in enumerate(objs, start=1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    xref_pos = len(out)
    total = len(objs) + 1
    out += b"xref\n0 %d\n0000000000 65535 f \n" % total
    for offset in offsets:
        out += b"%010d 00000 n \n" % offset
    out += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (total, xref_pos)
    return bytes(out)


def _render_png(lines: list[str]) -> bytes | None:
    """Render text lines to PNG bytes, or None when Pillow is unavailable."""
    try:
        from PIL import Image, ImageDraw
    except ImportError:
        return None
    image = Image.new("RGB", (1200, 320), "white")
    draw = ImageDraw.Draw(image)
    try:
        from PIL import ImageFont

        font = ImageFont.load_default(size=36)
    except (ImportError, TypeError):
        font = ImageDraw.getfont()
    y = 24
    for line in lines:
        draw.text((24, y), line, fill="black", font=font)
        y += 56
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _samples() -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Build (samples, skipped) — gold cases, born-digital PDF, rendered PNG."""
    samples: list[dict[str, Any]] = []
    dataset = load_dataset_document(_GOLD_DATASET)
    for case in dataset.cases:
        content = case.content
        if content is None:
            continue
        samples.append(
            {
                "name": f"gold-v1:{case.id}",
                "mime_type": case.mime_type,
                "source": "gold-v1",
                "content": content,
            }
        )
    samples.append(
        {
            "name": "synthetic-born-digital-pdf",
            "mime_type": "application/pdf",
            "source": "synthetic",
            "content": _born_digital_pdf(
                [
                    [
                        "Acme Supplies",
                        "Invoice INV-1001",
                        "Date: 2026-12-01",
                        "Total due: 118.00",
                    ],
                    ["Remit payment to Acme Supplies", "Reference INV-1001"],
                ]
            ),
        }
    )
    skipped: list[dict[str, Any]] = []
    png = _render_png(
        ["Acme Supplies", "Invoice INV-1001", "Date: 2026-12-01", "Total due: 118.00"]
    )
    if png is None:
        skipped.append(
            {
                "name": "synthetic-rendered-png",
                "reason": "Pillow (PIL) is not available in this environment",
            }
        )
    else:
        samples.append(
            {
                "name": "synthetic-rendered-png",
                "mime_type": "image/png",
                "source": "synthetic",
                "content": png,
            }
        )
    return samples, skipped


def _run_parser(name: str, provider: OCRProvider, sample: dict[str, Any]) -> dict[str, Any]:
    """Run one parser on one sample; errors are recorded, never raised."""
    started = time.perf_counter()
    try:
        result = provider.extract_text(
            content=sample["content"], mime_type=str(sample["mime_type"])
        )
    except Exception as exc:
        return {
            "parser": name,
            "pages": None,
            "chars": None,
            "text_sha256": None,
            "needle_hits": 0,
            "needle_total": len(_NEEDLES),
            "bbox_items": 0,
            "elapsed_s": round(time.perf_counter() - started, 3),
            "error": f"{type(exc).__name__}: {exc}",
            "parser_version": None,
            "output_sha256": None,
        }
    normalized = " ".join("\n".join(page.text for page in result.pages).split())
    return {
        "parser": name,
        "pages": len(result.pages),
        "chars": len(normalized),
        "text_sha256": hashlib.sha256(normalized.encode("utf-8")).hexdigest(),
        "needle_hits": sum(1 for needle in _NEEDLES if needle in normalized),
        "needle_total": len(_NEEDLES),
        "bbox_items": sum(len(page.items or ()) for page in result.pages),
        "elapsed_s": round(time.perf_counter() - started, 3),
        "error": None,
        "parser_version": result.parser_version,
        "output_sha256": result.output_sha256,
    }


def main(argv: list[str] | None = None) -> int:
    """Benchmark entry point; see module docstring for flags and exit codes."""
    arg_parser = argparse.ArgumentParser(
        prog="benchmark_parsers",
        description="Compare Tesseract and LiteParse OCR on synthetic samples.",
    )
    arg_parser.add_argument("--output", default=None, help="also write JSON report here")
    arg_parser.add_argument(
        "--ocria",
        action="store_true",
        help="also run liteparse with the ocria-nano backend (may pull a model)",
    )
    args = arg_parser.parse_args(argv)

    parsers: list[tuple[str, OCRProvider]] = [
        ("tesseract", TesseractOCRProvider()),
        ("liteparse-tesseract", LiteParseOCRAdapter(backend="tesseract")),
    ]
    if args.ocria:
        parsers.append(("liteparse-ocria-nano", LiteParseOCRAdapter(backend="ocria-nano")))

    samples, skipped = _samples()
    report_samples: list[dict[str, Any]] = []
    for sample in samples:
        report_samples.append(
            {
                "name": sample["name"],
                "mime_type": sample["mime_type"],
                "source": sample["source"],
                "size_bytes": len(sample["content"]),
                "results": [_run_parser(name, provider, sample) for name, provider in parsers],
            }
        )
    report: dict[str, Any] = {
        "description": (
            "Synthetic plumbing/layout evidence only — not invoice accuracy. "
            "chars/text_sha256 are over whitespace-normalized joined page text."
        ),
        "needles": list(_NEEDLES),
        "parsers": [name for name, _provider in parsers],
        "samples": report_samples,
        "skipped_samples": skipped,
    }
    rendered = json.dumps(report, indent=2)
    if args.output is not None:
        try:
            Path(str(args.output)).write_text(rendered + "\n", encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"error: cannot write report to {args.output}: {exc}\n")
            return 2
    sys.stdout.write(rendered + "\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
