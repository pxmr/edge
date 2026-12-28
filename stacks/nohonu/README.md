# Nohonu

Adapted edge-owned manifest for the `nohonu` stack, copied from `pxmr/nohonu`'s
`deploy/compose.yaml` plus its `compose.override.yaml`.

- Published image pins only; service aliases `nohonu-web` / `nohonu-backend`
  on default `nohonu_default`.
- Explicit named volume `nohonu_nohonu_data` preserves live tenant/site data.
- Hardening inlined: `cap_drop: ALL`, web nginx `cap_add`s,
  `no-new-privileges`, backend user `node`.
- Manual stateful stack (not auto-deployed by `edge-apps.timer`).
- `.github/workflows/pin-nohonu.yml` opens digest-pin PRs for it.
