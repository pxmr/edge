# Unrom

Adapted edge-owned manifest for the `unrom` stack, copied from
`pxmr/unrom`'s `deploy/compose.yaml` plus its `compose.override.yaml` for the
target stack layout.

- Published image pins only (no build contexts, no host-published debug ports).
- `api`/`web` stay on the default `unrom_default` network with aliases
  `unrom-api`/`unrom-web` for Caddy.
- `cap_drop: ALL` and `no-new-privileges` are inlined.
- Bundled Caddy and freshdock are omitted; edge's Caddy is the only proxy.

The live host still runs the stack from `/srv/unrom` until the wider
stack-layout cutover; this manifest is validated by `bin/architecture_model.py`
but not deployed yet.
