# TODO

Open work for the edge host. The deployment target and current live inventory
are described in [`docs/deployment.md`](docs/deployment.md); the security
baseline is in [`docs/security.md`](docs/security.md).

Ground rules: no container holds a writable Docker socket. Stateless app
updates run from `bin/app-deploy.sh` (`edge-apps.timer`); stateful stacks stay
manual. Public apps each have their own compose network; only the proxy joins
them all. OpenCode runs as the dedicated unprivileged `opencode` user; admin
UIs are behind Authelia (`auth.prmcn.dynv6.net`).

## Done (as of 2026-12-17)

- [x] Umami compose + pinned Umami/Postgres digests in `stacks/umami/`.
- [x] Authelia SSO/MFA stack + Caddy `forward_auth` gate for analytics, netdata,
      uptime-kuma (`stacks/authelia/`, `snippets/authelia.caddyfile`);
      Immich and Seafile keep their own auth for native clients.
- [x] Product-named private hostnames (`immich`, `seafile`, `netdata`, `kuma`,
      `opencode`) with 308 redirects from the old `photos`, `drive`, `ns`,
      `status`, `oc` names.
- [x] Private-stack migration from the old VPS complete (Immich, Seafile,
      netdata, uptime-kuma); `photos.petermichon.fr` kept as direct Immich
      alias for existing app profiles.
- [x] Fail2ban login rate limits for Immich and Seafile (10 failures / 10 min,
      1 h ban), sharing the forward-chain nftables action pattern.
- [x] Edge updated and rebooted 2026-12-17 (kernel 6.12.122, Docker 29.10.2,
      containerd 2.4.3).
- [x] Per-app network isolation; Caddy static edge IP `172.20.0.250`; opencode
      port 4096 only reachable from the proxy.
- [x] OpenCode dedicated user `/home/opencode` (no sudo/docker), password
      rotated, permission rules installed (shell ask-by-default allowlist,
      secret read denies), fail2ban action blocks both TCP and UDP/HTTP-3.
- [x] Container hardening (cap_drop ALL, no-new-privileges, non-root where
      possible; Umami/Postgres digest-pinned).
- [x] Laptop SSH keys passphrase-protected (local, not in repo).
- [x] Nohonu security fixes: path traversal + `siteId` validation, session
      expiry/revocation, scrypt hashing, auth rate limits/body limits, SVG
      icon sandbox, visitor IP auth/masking, domain/subdomain uniqueness.
- [x] Unrom security fixes: React Router 8.5.4, `/api` proxy validation,
      open-redirect fix, Images workflow gated on CI success.
- [x] `logs.unrom.com` Basic-auth still in use; `/etc/edge/stats-auth` remains
      required for Caddy startup.

## App stack consolidation

- [ ] Copy/adapt the unrom compose file into `stacks/unrom/compose.yaml`,
      including the untracked `compose.override.yaml` (network aliases,
      hardening, bundled Caddy disabled). Version that override in the unrom
      repository so a clean redeploy cannot silently break routing/hardening.
- [ ] Version the other host-side `compose.override.yaml` files (nohonu,
      namecada, veodee, hardvoxel) in their app repos; currently they exist only
      on the host.
- [ ] Inventory nohonu and veodee compose files, environment keys and volumes,
      then fill their "Secrets" column in `docs/deployment.md`.
- [ ] Remove the old `/srv/<app>` stacks after a successful cutover.
- [ ] Migrate the live host to the target layout without losing named volumes.
- [ ] Test the whole stack on a throwaway host before touching production.
- [ ] Preserve existing volume names explicitly (`umami_db-data`,
      `nohonu_nohonu_data`, `edge_*`) so a project rename does not orphan data.
- [ ] Move platformer off the `edge` network and fix its saved compose path
      (still points at `/home/debian/git/platformer` after the home move).

## Secrets, images, backups

- [ ] Pin remaining production app images by digest (`:latest` on unrom,
      namecada, veodee, analytics) and wire Renovate across app repos; gate
      digest bumps on review/merge.
- [ ] Move app secrets to `/etc/edge/<stack>.env` with `.env.example` templates.
- [ ] Remove stale secrets/envs from unused stacks (`/opt/seafile/.env`,
      `/home/debian/docker/immich/.env` if still unused) and document rotation.
- [ ] Add `bootstrap.sh`, `backup.sh` and a tested restore procedure.
- [ ] Version `umami-backup` next to the retention job; move retention units to
      a versioned installer or Compose sidecar.

## Monitoring and auth

- [ ] Add an external uptime check (Healthchecks.io, UptimeRobot, another host)
      with TLS-expiry monitoring for apex hosts; the on-host timer cannot see a
      dead host.
- [ ] Configure Authelia SMTP notifier (identity-verification codes currently
      go to `/srv/authelia/data/notification.txt`).
- [ ] Protect `logs.unrom.com` and `stats.unrom.com` with Authelia if desired:
      add `auth.unrom.com` DNS + cookie domain, then add `forward_auth` (keep
      Umami collect endpoints public).
- [ ] `logs.unrom.com` 401s are outside fail2ban; revisit if it starts getting
      hit.

## Security and host

- [ ] Re-check host hardening after a rebuild (SSH, fail2ban, ufw, Authelia; see
      `docs/security.md`).
- [ ] Nohonu remaining: cap ZIP decompression (size/file count) and stream
      GitHub archive downloads before the 50 MB check; validate `ref`.
- [ ] Unrom remaining: stream/cache `/api/export/*` files, short-circuit HEAD,
      add CSP/frame headers, SRI/CSP allowlist for analytics script, validate
      `cipheros` URLs, pin base images/Actions and upgrade Hono patch versions.
- [ ] Add app-specific CSP; assess `X-Frame-Options` before applying it to
      customer domains.
- [x] Fix `bin/health.sh` legacy `oc.metal.*` check (expects 401, gets 301) so
      deploys don't log a false warning.

## Docs

- [ ] Refresh `docs/deployment.md` / `README.md` for current layouts, network
      names, Authelia, and host overrides.
- [ ] Keep `/home/p/Documents/Chat/vps-current-issues.md` updated or remove it
      once superseded by this file.
