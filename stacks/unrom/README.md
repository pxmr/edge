# Unrom

Adapted edge-owned manifest for the `unrom` stack, copied from
`pxmr/unrom`'s `deploy/compose.yaml` plus its `compose.override.yaml` for the
target stack layout.

- Published image pins only (no build contexts, no host-published debug ports).
- `api`/`web` stay on the default `unrom_default` network with aliases
  `unrom-api`/`unrom-web` for Caddy.
- `cap_drop: ALL` and `no-new-privileges` are inlined.
- Bundled Caddy and freshdock are omitted; edge's Caddy is the only proxy.

The live host runs this edge-owned manifest (`docker compose up -d --wait` in
this directory); `bin/app-deploy.sh` uses it without a per-stack git pull, and
`.github/workflows/pin-unrom.yml` opens digest-pin PRs for it.
