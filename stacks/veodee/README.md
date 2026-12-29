# Veodee

Adapted edge-owned manifest for the `veodee` static PWA, copied from
`pxmr/veodee`'s `deploy/compose.yaml` plus its `compose.override.yaml`.

- Published image pin only; service name stays `veodee` for Caddy.
- Static PWA: no environment variables, no env file, no host secrets, and no
  persistent volumes (playlists live in browser `localStorage`).
- Runs on default `veodee_default`; `cap_drop: ALL`, nginx `cap_add`s and
  `no-new-privileges` inlined; freshdock omitted.
- Live host runs this manifest; `.github/workflows/pin-apps.yml` opens
  digest-pin PRs for it.
