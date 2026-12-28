# Hardvoxel

Adapted edge-owned manifest for the `hardvoxel` site, copied from
`pxmr/hardvoxel`'s `deploy/compose.yaml` plus its `compose.override.yaml`.

- `pxmr/hardvoxel` CI publishes `ghcr.io/pxmr/hardvoxel-web`; this manifest pins
  image tag + digest and runs on default `hardvoxel_default`.
- `cap_drop: ALL` and `no-new-privileges` inlined; no build context or source
  directory needed on the host.
- Auto-deployed by `bin/app-deploy.sh`; `.github/workflows/pin-hardvoxel.yml`
  opens digest-pin PRs.
