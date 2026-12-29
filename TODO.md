# TODO

Open work for the edge host. The deployment target and current live inventory
are described in [`docs/deployment.md`](docs/deployment.md); the security
baseline is in [`docs/security.md`](docs/security.md).

Ground rules: no container holds a writable Docker socket. Stateless app
updates run from `bin/app-deploy.sh` (`edge-apps.timer`); stateful stacks stay
manual. Public apps each have their own compose network; only the proxy joins
them all. OpenCode runs in a hardened container as unprivileged uid/gid 1001
(host `opencode.service` stopped/disabled); admin UIs are behind Authelia
(`auth.prmcn.dynv6.net`).

## Residual risks (prioritized work queue)

- [ ] **OpenCode kernel isolation (optional):** consider a separate VM if
      kernel-level isolation is wanted. The container already removes host
      namespace/filesystem/network access, and GitHub PAT/SSH credentials have
      been stripped; only model auth and the Basic-auth password remain.
- [ ] **Backups and restore:** add `backup.sh`, a tested restore procedure and
      a schedule (explicitly deferred earlier; covers Immich, Seafile, Authelia,
      Umami and other stateful data).
- [ ] **External uptime/TLS monitoring:** configure an external check
      (Healthchecks.io/UptimeRobot/another host) for `nohonu.com` and
      `unrom.com` plus TLS expiry, and point `MONITOR_PING_URL` at a
      dead-man's-switch.
- [ ] **Authelia SMTP notifier:** configure SMTP so identity-verification codes
      are delivered by email instead of `/srv/authelia/data/notification.txt`.
- [ ] **Seafile/Seadoc upgrade:** plan and test the major Seafile/Seadoc upgrade
      (currently `13.0.25`/old Seadoc); complete a tested restore before
      touching production.
- [ ] **Inventory nohonu/veodee:** record their compose files, environment keys
      and volumes and fill their "Secrets" column in `docs/deployment.md`.
- [ ] **Throwaway-host test:** validate the whole stack on a throwaway host
      before touching production (especially before Seafile upgrade/migration).
- [ ] **Version Umami maintenance:** version `umami-backup` next to the
      retention job and move retention units to a versioned installer or
      Compose sidecar.
- [ ] **Re-check host hardening:** after rebuilds verify SSH, fail2ban, ufw and
      Authelia against `docs/security.md`; confirm `docs/security.md` no longer
      lists stale reboot/version state.
- [ ] **Refresh docs:** update `docs/deployment.md` and `README.md` for current
      layouts, network names, Authelia and host overrides; keep
      `/home/p/Documents/Chat/vps-current-issues.md` updated or remove it once
      superseded.

## Done (as of 2026-12-25)

- [x] Version host-side compose overrides for unrom, namecada, veodee, nohonu
      and hardvoxel in their app repositories.
- [x] Add adapted unrom manifest at `stacks/unrom/compose.yaml` (no build
      contexts, no host-published debug ports, no bundled Caddy); cut over
      live unrom to it, switch app-deploy and add `pin-unrom.yml`, remove
      `/srv/unrom`.
- [x] Add adapted namecada manifest at `stacks/namecada/compose.yaml`; cut
      over live namecada, switch app-deploy, add `pin-namecada.yml`, remove
      `/srv/namecada`.
- [x] Add adapted veodee manifest at `stacks/veodee/compose.yaml`; cut over
      live veodee, switch app-deploy, add `pin-veodee.yml`, remove
      `/srv/veodee`.
- [x] Add adapted nohonu manifest at `stacks/nohonu/compose.yaml` (explicit
      `nohonu_nohonu_data` volume preserved); cut over live nohonu, add
      `pin-nohonu.yml`, remove `/srv/nohonu`.
- [x] Cut over authelia to `/srv/edge/stacks/authelia`; removed old
      `/srv/authelia` compose/config, kept user DB and data under
      `/srv/authelia`.
- [x] Cut over umami to `/srv/edge/stacks/umami`; moved `.env` to
      `/etc/edge/umami.env`, kept `umami_db-data`, synced retention unit,
      removed `/srv/umami`.
- [x] Publish hardvoxel image from CI, add `stacks/hardvoxel/compose.yaml` +
      `pin-hardvoxel.yml`, cut over live and remove `/srv/hardvoxel`.
- [x] Audited remaining `/srv` entries: only live data dirs remain (authelia
      data, immich data, karakeep data, kuma-backups); removed empty
      `/srv/seafile`, stale `/srv/karakeep/compose.yaml` symlink and obsolete
      ad-hoc `/srv/backup` snapshots; versioned analytics refresh scripts under
      `stacks/analytics/scripts/` and removed `/srv/analytics`.
- [x] Move OpenCode into a hardened container at `stacks/opencode/`
      (`opencode_default` joined only by Caddy, read-only root, cap drop,
      no-new-privileges, `/home/opencode` bind mount, no host port/ufw
      exception), preserving existing state and stopping/disabling the host
      `opencode.service`.
- [x] Strip OpenCode/debian GitHub PAT and SSH client keys (`github`,
      `rsync_b`, `unrom_agent_signing`), stale signing config, old env copy and
      credential-bearing backups; keep only model auth and Basic-auth password.
- [x] Review app-auth exceptions (Immich, Seafile, Karakeep, opencode): keep
      app auth because forward_auth breaks native clients; documented accepted
      controls and client-compatible OIDC/TOTP alternatives in
      `docs/security.md`.
- [x] Split Umami: public collector paths on `stats.unrom.com`, admin UI
      `umami.prmcn.dynv6.net` behind Authelia; fresh-DB admin password guard
      (`stacks/umami/`).
- [x] Karakeep fail2ban jail (`caddy-karakeep`, forward-chain nftables action);
      integration contract and on-host ban/unban verified.
- [x] Pin remaining production images (`unrom`, `namecada`, `veodee`,
      `analytics`) by immutable tag and digest; app image workflows and the
      scheduled edge analytics workflow open digest-bump PRs for review.
- [x] Seafile admin email/password variables are required; live defaults ruled
      out.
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
- [x] Moved `logs.prmcn.dynv6.net` behind Authelia forward-auth (MFA) and
      removed `/etc/edge/stats-auth` Basic-auth secret.
- [x] Added `platform_headers` baseline (X-Frame-Options DENY, CSP
      `frame-ancestors 'none'`, minimal Permissions-Policy) for platform-owned
      hosts; documented customer-domain/`*.nohonu.com` exceptions.
- [x] Unrom data-path hardening: streamed/cacheable exports with HEAD/ETag/304,
      CipherOS reference-URL validation, analytics script SRI + CSP allowlist
      (`unrom` 0bca1c2, edge `83d6a7f`).
- [x] Unrom dependency/build hardening: pinned `node:24-bookworm-slim` digest,
      pinned all workflow Actions by SHA, upgraded Hono 4.13.28 and
      @hono/node-server 2.2.0 (`npm audit` 0); images `1340320` pinned via edge
      PR #9.
- [x] Nohonu archive/ref hardening: capped ZIP extraction (1000 files, 50 MB
      per file, 100 MB uncompressed total), streamed GitHub archive downloads
      with early 50 MB cutoff, validated Git refs (`nohonu` 70870b2; edge PR
      #10).
- [x] App-specific CSPs for all remaining platform hosts: Nohonu, Immich,
      Karakeep, Seafile, Umami, analytics, Doku, Kuma, Beszel, GoAccess logs;
      platform framing/permissions baseline and customer-domain exception
      documented.
- [x] Secrets consolidation: moved Immich/Karakeep/Seafile env files to
      `/etc/edge/{immich,karakeep,seafile}.env` (600 debian:debian), versioned
      templates and `docs/secrets.md`, updated compose/backup path, removed
      stale `/home/debian/docker/immich/.env` and unused `AUTH_HASH`.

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
