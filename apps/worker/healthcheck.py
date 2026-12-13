"""Worker healthcheck: usable as a container HEALTHCHECK / CLI probe."""

from __future__ import annotations

import argparse
import json
from typing import Any


def check_worker(timeout: float = 2.0, *, inspect_obj: Any | None = None) -> dict[str, Any]:
    """Ping workers via Celery broadcast. OK only when a worker responds."""
    try:
        from apps.worker.celery_app import app

        inspector = inspect_obj or app.control.inspect(timeout=timeout)
        ping = inspector.ping() or {}
    except Exception as exc:
        return {"ok": False, "workers": [], "error_type": type(exc).__name__}
    workers = sorted(ping.keys()) if isinstance(ping, dict) else []
    return {"ok": bool(workers), "workers": workers}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Celery worker healthcheck")
    parser.add_argument("--timeout", type=float, default=2.0)
    args = parser.parse_args(argv)
    result = check_worker(timeout=args.timeout)
    print(json.dumps(result))  # noqa: T201 - CLI probe output
    return 0 if result["ok"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
