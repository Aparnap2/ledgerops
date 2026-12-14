# Local setup (synthetic demo)

The fastest, fully offline way to see the purchase-invoice workflow is the
synthetic demo:

```bash
scripts/demo.sh up
```

- Web: <http://localhost:3010>
- API docs: <http://localhost:8010/api/docs>
- Sign in: `owner@demo-firm.example` / `demo-local-demo-local-demo1`
  (override with `DEMO_OWNER_PASSWORD`).

Useful commands:

| Command | Effect |
|---|---|
| `scripts/demo.sh status` | show processes/containers/health |
| `scripts/demo.sh down` | stop demo processes/containers, keep data |
| `scripts/demo.sh reset` (or `uv run python -m scripts.demo_reset`) | wipe demo volumes + `.demo/` state, then re-run `up` |
| `scripts/demo.sh seed` | (re)run the idempotent demo upload |

The demo uses its own compose project (`ledgerops-demo`), ports
5444 (Postgres), 6391 (Redis), 8010 (API) and 3010 (web), so it can run
beside the dev stack without touching it. Local setup for the real
development stack is in the README quickstart.

What you will see (five synthetic invoices): the clean one with no
issues, one with a missing required field (`VAL-001`), one with a total
mismatch (`VAL-008`), and a duplicate pair (`VAL-009` on the resubmitted
copy). See [DEMO_WALKTHROUGH.md](DEMO_WALKTHROUGH.md) and
[PRODUCT_SCOPE.md](PRODUCT_SCOPE.md).
