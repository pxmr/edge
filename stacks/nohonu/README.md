# Nohonu

Adapted edge-owned manifest for the `nohonu` stack, copied from `pxmr/nohonu`'s
`deploy/compose.yaml` plus its `compose.override.yaml`.

- Published image pins only; service aliases `nohonu-web` / `nohonu-backend`
  on default `nohonu_default`.
- Backend environment is set inline in `compose.yaml`: `PORT=8080`,
  `SITES_DIR=/data/sites`, `DATABASE_URL=file:/data/nohonu.db`,
  `SUBDOMAIN_BASE=nohonu.com`, and optional `COMMIT_SHA` (defaults to
  `unknown`). The web service has no environment variables. No env file or
  host secrets are used.
- Explicit named volume `nohonu_nohonu_data` mounts at `/data` and preserves
  the SQLite database and tenant/site data.
- Hardening inlined: `cap_drop: ALL`, web nginx `cap_add`s,
  `no-new-privileges`, backend user `node`.
- Manual stateful stack (not auto-deployed by `edge-apps.timer`).
- `.github/workflows/pin-apps.yml` opens digest-pin PRs for it.
