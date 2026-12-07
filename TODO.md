# TODO

Open work for the edge host. The deployment target and current live inventory
are described in [`docs/deployment.md`](docs/deployment.md); the security
baseline is in [`docs/security.md`](docs/security.md).

Ground rules: no container holds a writable Docker socket. Stateless app
updates run from `bin/app-deploy.sh` (`edge-apps.timer`); stateful stacks stay
manual.

## App stack consolidation

- [ ] Move the Umami compose file into `stacks/umami/compose.yaml`.
- [ ] Copy/adapt the unrom compose file into `stacks/unrom/compose.yaml`,
      including the untracked `compose.override.yaml` (edge aliases, bundled
      Caddy disabled). Version that override in the unrom repository so a clean
      redeploy cannot silently break routing.
- [ ] Inventory nohonu and veodee compose files, environment keys and volumes,
      then fill their "Secrets" column in `docs/deployment.md`.
- [ ] Remove the old `/srv/<app>` stacks after a successful cutover.
- [ ] Migrate the live host to the target layout without losing named volumes.
- [ ] Test the whole stack on a throwaway host before touching production.
- [ ] Preserve existing volume names explicitly (`umami_db-data`,
      `nohonu_nohonu_data`, `edge_*`) so a project rename does not orphan data.

## Secrets, images, backups

- [ ] Move app secrets to `/etc/edge/<stack>.env` with `.env.example` templates.
- [ ] Pin production images by digest, not floating tags, and document the bump
      process (Renovate PR + merge).
- [ ] Add `bootstrap.sh`, `backup.sh` and a restore procedure.

## Retention and stateful services

- [ ] Version `umami-backup` next to the retention job.
- [ ] Move retention from hand-installed systemd units to either a versioned
      installer or a Compose sidecar.

## Monitoring

- [ ] Add an external uptime check (Healthchecks.io, UptimeRobot, another host)
      with TLS-expiry monitoring for the apex hosts; the on-host timer cannot
      see a dead host.

## Security and host

- [ ] Schedule the pending reboot for kernel 6.12.118: it drops every site and
      kills the opencode agent.
- [ ] Re-check host hardening after a rebuild (SSH, fail2ban, ufw; see
      `docs/security.md`).
- [ ] Add app-specific CSP; assess `X-Frame-Options` before applying it to
      customer domains.
- [ ] `logs.unrom.com` 401s are outside fail2ban; revisit if it starts getting
      hit.
