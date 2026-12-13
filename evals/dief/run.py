"""CLI shim so ``python -m evals.dief.run`` works (implementation in runner)."""

from evals.dief.runner import main

__all__ = ["main"]

if __name__ == "__main__":
    raise SystemExit(main())
