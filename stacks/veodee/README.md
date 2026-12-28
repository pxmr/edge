# Veodee

Adapted edge-owned manifest for the `veodee` static PWA, copied from
`pxmr/veodee`'s `deploy/compose.yaml` plus its `compose.override.yaml`.

- Published image pin only; service name stays `veodee` for Caddy.
- Runs on default `veodee_default`; `cap_drop: ALL`, nginx `cap_add`s and
  `no-new-privileges` inlined; freshdock omitted.
- Live host runs this manifest; `.github/workflows/pin-veodee.yml` opens
  digest-pin PRs for it.
