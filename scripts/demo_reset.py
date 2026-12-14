"""Reset the synthetic demo: wipe its compose volumes and local state.

Delegates to ``scripts/demo.sh reset``; this wrapper exists so the reset
entry point has a stable, greppable name (see the demo plan). Requires
that no other API/web process on ports 8010/3010 is needed — call this
only while the demo is stopped.

Usage::

    uv run python -m scripts.demo_reset
"""

from __future__ import annotations

import subprocess
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main() -> int:
    result = subprocess.run(  # noqa: S603 - fixed argv, no untrusted input
        ["/usr/bin/env", "bash", str(ROOT / "scripts" / "demo.sh"), "reset"],
        cwd=str(ROOT),
        check=False,
    )
    return result.returncode


if __name__ == "__main__":
    raise SystemExit(main())
