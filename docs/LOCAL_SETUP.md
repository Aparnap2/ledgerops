# Local setup (synthetic demo)

The fastest, fully offline way to see the purchase-invoice workflow is the
synthetic demo:

```bash
scripts/demo.sh up
```

It prints the URLs (web <http://localhost:3010>, API docs
<http://localhost:8010/api/docs>) and the demo sign-in. The demo runs in
its own compose project with its own ports and volumes, so it never
touches the development stack. The sign-in password is random per demo
instance: it is printed by `up` and persisted in `.demo/demo-password`
(mode 0600); set `DEMO_OWNER_PASSWORD` (or `DEMO_PG_PASSWORD`) before
a fresh `up` to override.

| Command | Effect |
|---|---|
| `scripts/demo.sh up` | start infra, migrate, provision the demo firm, seed, serve |
| `scripts/demo.sh status` | show processes/containers/health |
| `scripts/demo.sh down` | stop demo processes/containers, keep data |
| `scripts/demo.sh reset` | wipe demo volumes + `.demo/` state (run `up` afterwards) |
| `scripts/demo.sh seed` | (re)run the idempotent demo upload |

The scenario details and the walkthrough are in
[DEMO_WALKTHROUGH.md](DEMO_WALKTHROUGH.md). Development-stack setup is the
README quickstart.
