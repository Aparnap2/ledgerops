"""Deterministic synthetic corpus generator for DIEF (plumbing evidence only).

Usage::

    uv run python -m evals.dief.synthetic --output DIR

Writes a small corpus (``manifest.json`` plus document files) of
``source_kind="synthetic-rendered"`` samples only:

1. a born-digital 1-page PDF (handcrafted text-stream PDF),
2. a born-digital 2-page PDF (page 2 is a delivery note),
3. a rendered PNG invoice via Pillow (``ImageDraw`` text, default font),
4. optionally the same PNG rotated by 2 degrees.

These samples exist to prove the evaluation plumbing end to end. They are
NOT invoice-accuracy evidence: the text is generated here, the gold is the
text that was rendered, and no real document is involved. Bytes are
deterministic for a given environment (fixed PDF content; PNG rendering is
deterministic for identical pixels).

When Pillow is unavailable the PNG samples are skipped and the reason is
recorded in the manifest ``generation_log`` (and printed by the CLI).
"""

import argparse
import hashlib
import importlib
import io
import json
import sys
from pathlib import Path
from typing import Any

__all__ = ["generate_synthetic_corpus", "main"]

_SUPPLIER = "Acme Supplies"
_GSTIN = "29ABCDE1234F1Z5"


def _invoice_lines(invoice_number: str, invoice_date: str) -> list[str]:
    """Rendered invoice lines for one synthetic invoice (page 1)."""
    return [
        _SUPPLIER,
        f"Invoice {invoice_number}",
        f"Date: {invoice_date}",
        f"GSTIN: {_GSTIN}",
        "Taxable value: 100.00",
        "Tax amount: 18.00",
        "Total due: 118.00",
    ]


def _invoice_gold(
    invoice_number: str,
    invoice_date: str,
    *,
    extra_evidence: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """Gold for a rendered invoice: critical values plus exact source lines."""
    evidence: list[dict[str, Any]] = [
        {"field": "supplier_name", "page": 1, "source_text": _SUPPLIER},
        {
            "field": "invoice_number",
            "page": 1,
            "source_text": f"Invoice {invoice_number}",
        },
        {"field": "invoice_date", "page": 1, "source_text": f"Date: {invoice_date}"},
        {"field": "supplier_gstin", "page": 1, "source_text": f"GSTIN: {_GSTIN}"},
        {"field": "taxable_value", "page": 1, "source_text": "Taxable value: 100.00"},
        {"field": "grand_total", "page": 1, "source_text": "Total due: 118.00"},
    ]
    if extra_evidence:
        evidence.extend(extra_evidence)
    return {
        "document_type": "PURCHASE_INVOICE",
        "critical": {
            "supplier_name": _SUPPLIER,
            "invoice_number": invoice_number,
            "invoice_date": invoice_date,
            "supplier_gstin": _GSTIN,
            "taxable_value": "100.00",
            "grand_total": "118.00",
        },
        "evidence": evidence,
    }


def _born_digital_pdf(pages_lines: list[list[str]]) -> bytes:
    """Handcraft a minimal deterministic multi-page PDF with Helvetica text."""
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


def _render_png(lines: list[str], *, rotate_degrees: float = 0.0) -> bytes | None:
    """Render ``lines`` to PNG bytes via Pillow, or None when unavailable.

    Pillow is imported lazily and dynamically so this module (and the test
    suite) never hard-depends on it: a missing optional dependency skips the
    PNG samples instead of failing generation.
    """
    try:
        image_module: Any = importlib.import_module("PIL.Image")
        draw_module: Any = importlib.import_module("PIL.ImageDraw")
        font_module: Any = importlib.import_module("PIL.ImageFont")
    except ImportError:
        return None
    image = image_module.new("RGB", (1200, 480), "white")
    draw = draw_module.Draw(image)
    try:
        font = font_module.load_default(size=36)
    except (AttributeError, TypeError):
        font = font_module.load_default()
    y = 24
    for line in lines:
        draw.text((24, y), line, fill="black", font=font)
        y += 56
    if rotate_degrees:
        image = image.rotate(rotate_degrees, expand=True, fillcolor="white")
    buffer = io.BytesIO()
    image.save(buffer, format="PNG")
    return buffer.getvalue()


def _sample_specs() -> tuple[list[dict[str, Any]], list[str]]:
    """Build (samples, generation_log); each sample carries bytes + gold."""
    log: list[str] = []
    specs: list[dict[str, Any]] = [
        {
            "id": "synthetic-born-digital-1page",
            "file": "synthetic-born-digital-1page.pdf",
            "content": _born_digital_pdf([_invoice_lines("INV-1001", "2026-12-01")]),
            "gold": _invoice_gold("INV-1001", "2026-12-01"),
        },
        {
            "id": "synthetic-born-digital-2page",
            "file": "synthetic-born-digital-2page.pdf",
            "content": _born_digital_pdf(
                [
                    _invoice_lines("INV-1002", "2026-12-02"),
                    [
                        "Delivery note DN-2002",
                        "Delivered to Buyer Co",
                        "Reference INV-1002",
                    ],
                ]
            ),
            "gold": _invoice_gold(
                "INV-1002",
                "2026-12-02",
                extra_evidence=[
                    {
                        "field": "delivery_reference",
                        "page": 2,
                        "source_text": "Delivery note DN-2002",
                    }
                ],
            ),
        },
    ]
    log.append("generated synthetic-born-digital-1page.pdf (born-digital 1-page PDF)")
    log.append("generated synthetic-born-digital-2page.pdf (born-digital 2-page PDF)")

    png_lines = _invoice_lines("INV-1003", "2026-12-03")
    png = _render_png(png_lines)
    if png is None:
        log.append(
            "skipped synthetic-rendered-png: Pillow (PIL) is not available in this environment"
        )
        log.append(
            "skipped synthetic-rendered-png-rotated2: Pillow (PIL) is not "
            "available in this environment"
        )
    else:
        specs.append(
            {
                "id": "synthetic-rendered-png",
                "file": "synthetic-rendered-png.png",
                "content": png,
                "gold": _invoice_gold("INV-1003", "2026-12-03"),
            }
        )
        log.append("generated synthetic-rendered-png.png (rendered PNG invoice)")
        rotated = _render_png(png_lines, rotate_degrees=2.0)
        if rotated is None:
            log.append("skipped synthetic-rendered-png-rotated2: PNG rendering unavailable")
        else:
            specs.append(
                {
                    "id": "synthetic-rendered-png-rotated2",
                    "file": "synthetic-rendered-png-rotated2.png",
                    "content": rotated,
                    "gold": _invoice_gold("INV-1003", "2026-12-03"),
                }
            )
            log.append("generated synthetic-rendered-png-rotated2.png (PNG rotated 2 degrees)")
    return specs, log


def generate_synthetic_corpus(output_dir: str | Path) -> dict[str, Any]:
    """Generate the synthetic corpus into ``output_dir``; return the manifest.

    Overwrites same-named files deterministically. ``OSError`` (unwritable
    output directory) propagates to the caller.
    """
    root = Path(output_dir)
    root.mkdir(parents=True, exist_ok=True)
    specs, log = _sample_specs()

    cases: list[dict[str, Any]] = []
    for spec in specs:
        content: bytes = spec["content"]
        (root / str(spec["file"])).write_bytes(content)
        cases.append(
            {
                "id": spec["id"],
                "file": spec["file"],
                "sha256": hashlib.sha256(content).hexdigest(),
                "source_kind": "synthetic-rendered",
                "gold": spec["gold"],
            }
        )

    manifest: dict[str, Any] = {"version": 1, "generation_log": log, "cases": cases}
    (root / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")
    return manifest


def main(argv: list[str] | None = None) -> int:
    """CLI entry point. Returns 0 when a corpus was produced, 2 on OSError."""
    parser = argparse.ArgumentParser(
        prog="python -m evals.dief.synthetic",
        description="Generate the deterministic synthetic DIEF corpus.",
    )
    parser.add_argument("--output", required=True, help="corpus output directory")
    args = parser.parse_args(argv)

    try:
        manifest = generate_synthetic_corpus(str(args.output))
    except OSError as exc:
        sys.stderr.write(f"error: cannot generate synthetic corpus: {exc}\n")
        return 2

    for line in manifest["generation_log"]:
        sys.stdout.write(f"{line}\n")
    sys.stdout.write(f"wrote {len(manifest['cases'])} synthetic case(s) to {args.output}\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
