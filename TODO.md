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
      netdata, uptime-kuma).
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

## Caddy policy verification

Goal: machine-check the compiled Caddy routing/auth policy so accidental
exposure or auth bypasses fail CI/deploy instead of becoming production risk.
The policy source must be the compiled config (`caddy adapt` / admin API), not
a hand-written approximation.

- [x] Build a host/auth/upstream/redirect/log/TLS policy model from compiled
      Caddy JSON (`bin/caddy_policy.py`, `caddy-policy.json`).
- [x] Extend the policy model to path/method-aware request outcomes and copied
      header assertions (`forward_auth` X-Forwarded/copy headers, path rewrites,
      auth inheritance per path).
- [x] Add a CI + `bin/deploy.sh` invariant gate: fail on any public
      hostname/path without an explicit auth classification or explicit
      allowlist entry, non-allowlisted public upstream, unexpected route
      reachability, or unprotected legacy alias.
- [x] Exhaustively verify all configured host × path × method combinations map
      to exactly one intended route/auth/upstream (generate boundary probes
      from declared path patterns plus structural path-pattern coverage;
      unsupported method/header matchers fail closed).
- [x] Add Z3 symbolic checks for path-set properties: explicit path rules
      disjoint/cover all well-formed paths, no unreachable rules, and redirect
      Location cannot escape the allowed target host for any URI
      (`bin/caddy_symbolic_check.py`, runs in CI with test-only `z3-solver`).
- [x] Add a real-Caddy conformance suite in Docker with mock upstreams and a
      stub Authelia: assert status, redirects, upstream identity, copied
      headers, and access-log output. (`bin/caddy_integration_test.py`; runs in
      CI with the real `edge-caddy` image.)
- [x] Add a curated adversarial request corpus: encoded paths, double slashes,
      dot segments, Host casing/trailing dot/port, spoofed identity headers,
      method variations, WebSocket upgrades, query tricks.
      (`bin/caddy_integration_test.py`)
- [x] Find and fix trailing-dot Host fallthrough: custom-domain catch-all now
      rejects trailing-dot Host with 421 instead of routing to
      `nohonu-backend`; static policy checker models the guard.
- [x] Verify failure modes: Authelia denial/outage fails closed; upstream
      failure returns 502 without alternate routing; redirects preserve
      method/path; session cookies reach Authelia. (Expanded failure cases can
      still be added as the suite grows.)
- [x] Verify fail2ban/log contracts end-to-end: real Caddy log output for
      failed Immich/Seafile/opencode logins matches the deployed filter regexes
      (including opencode's Authorization-present rule and negative 200/no-auth
      cases), and jail log paths/actions match the compiled config.
      (`bin/caddy_integration_test.py`; ban/unban runtime was verified on the
      host.)
- [x] Make route/auth policy declarative: `caddy-policy.json` is the source of
      truth and `bin/caddy_render.py` generates `sites/*.caddyfile`;
      `bin/validate.sh` runs `caddy_render.py --check` so hand edits or stale
      generated config fail CI/deploy. Tests/probes are policy-derived.
- [x] Add live config drift monitoring: compare running Caddy admin config
      with compiled repo config + policy (`bin/caddy_drift_check.py`, wired into
      `edge-monitor.timer`).
- [x] Add external endpoint fingerprint probes from outside the host
      (`bin/public_conformance.py`: DNS/TLS validity, HTTP→HTTPS redirects,
      redirect targets, Authelia gates, app fingerprints, security headers,
      trailing-dot rejection).
- [x] Red-team Caddy-specific features: on-demand TLS/custom-domain gating
      (unverified SNI rejected, wildcard cert valid), trailing-dot Host,
      forwarded-header spoof overwrite, open-redirect path injection,
      malformed/ambiguous CL+TE requests, WebSocket/header handling.
      (`bin/public_conformance.py` + `bin/caddy_integration_test.py`)
- [x] Add an executable finite-state structural model
      (`bin/architecture_model.py`, `docs/architecture-model.md`): compose
      upstream/network reachability, fail2ban forward-chain ban invariants and
      reachable-state timing exploration, and deploy validate/apply/rollback
      state machine. It found and fixed validation-failure rollback drift in
      `bin/deploy.sh`; it does not replace the compiled-policy and real-Caddy
      checks above. (Chosen over Alloy/TLA+ to keep it runnable in CI/deploy
      without a JVM/solver toolchain; the invariants are the same.)

## Docs

- [ ] Refresh `docs/deployment.md` / `README.md` for current layouts, network
      names, Authelia, and host overrides.
- [ ] Keep `/home/p/Documents/Chat/vps-current-issues.md` updated or remove it
      once superseded by this file.
