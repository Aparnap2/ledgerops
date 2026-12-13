## What changed

- <!-- bulleted list of modified files / behaviours -->

## Test results

<!-- Paste the RAW output of the local gate run (scripts/gates.sh), not a summary.
     CI is the second line of defence, never the first place a failure surfaces. -->

## Gate checklist

- [ ] `uv run mypy backend apps` clean
- [ ] `pnpm -C apps/web tsc --noEmit` clean
- [ ] `uv run ruff format --check backend apps tests && uv run ruff check backend apps tests` clean
- [ ] `pnpm -C apps/web biome check .` clean
- [ ] `uv run pytest -m "not integration and not e2e and not security and not eval"` green (compose Postgres up)
- [ ] `pnpm -C apps/web test:unit` green
- [ ] Integration/security suites run if this PR touches a seam: `uv run pytest tests/integration tests/security`
- [ ] E2E run if this PR touches UI flows: `pnpm -C apps/web exec playwright test`

## Self-review

- [ ] Every commit is atomic, conventional (`feat(scope):`, `fix(scope):`, …) and independently green
- [ ] No secrets, credentials, `.env` files, or debug artifacts committed
- [ ] No `any` types / bare `print()` / `console.log()` in committed code
- [ ] No real API calls added to unit tests (mock at the HTTP boundary / cassettes)
- [ ] Migrations: no applied migration edited; new migration is additive/reversible where possible

## Unresolved issues / edge cases

- <!-- anything not solved, or "none" -->

## Links

<!-- Closes #<issue> (GitHub issues only) -->
