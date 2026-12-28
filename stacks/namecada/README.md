# Namecada

Adapted edge-owned manifest for the `namecada` static site, copied from
`pxmr/namecada`'s `apps/site/compose.yaml` plus its `compose.override.yaml`.

- Published image pin only; service name stays `namecada` for Caddy.
- Runs on default `namecada_default`; `cap_drop: ALL`, nginx `cap_add`s and
  `no-new-privileges` inlined; freshdock omitted.
- Live host runs this manifest; `.github/workflows/pin-namecada.yml` opens
  digest-pin PRs for it.
