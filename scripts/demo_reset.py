"""Reset the synthetic demo: wipe its compose volumes and local state.

Delegates to ``scripts/demo.sh reset``, which stops the demo processes and
containers itself before deleting the demo volumes and ``.demo/`` state.
Run ``scripts/demo.sh up`` afterwards to bring it back.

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
