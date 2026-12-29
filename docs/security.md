# Security baseline

Status: applied on the live host on 2026-11-23. The host files are versioned
here and installed by hand; re-check them after a rebuild.

## Host

### SSH

`host/sshd/00-hardening.conf` (named `00-` so it is read before later
drop-ins such as `50-cloud-init.conf`; OpenSSH keeps the first value):

- key-only: `PasswordAuthentication no`, `KbdInteractiveAuthentication no`
- `PermitRootLogin no` — root's key is inert; use `debian` + sudo
- `X11Forwarding no`
- `AllowTcpForwarding local` — keeps local SSH tunnels available, drops remote
  forwards
- `MaxAuthTries 3`

```sh
sudo install -m 644 host/sshd/00-hardening.conf /etc/ssh/sshd_config.d/
sudo rm -f /etc/ssh/sshd_config.d/99-hardening.conf
sudo sshd -t
sudo sshd -T | grep -E '^(permitrootlogin|passwordauthentication|kbdinteractiveauthentication|permitemptypasswords|x11forwarding|allowtcpforwarding) '
sudo systemctl reload ssh
```

Expected: `permitrootlogin no`, `passwordauthentication no`,
`kbdinteractiveauthentication no`, `permitemptypasswords no`,
`x11forwarding no`, `allowtcpforwarding local`.

### fail2ban

- `sshd`: Debian default, 3 failures / 5 min, 30 min ban.
- `opencode`: parses Caddy's JSON access log for failed Basic auth (401 with
  `Authorization` present), 10 failures / 10 min, 1 h ban.
- `immich`: parses `immich.log` for failed `POST /api/auth/login` (401),
  10 failures / 10 min, 1 h ban, table `f2b-immich`.
- `seafile`: parses `seafile.log` for failed `POST /api2/auth-token/` or
  `/api2/client-login/` (400/401/403), 10 failures / 10 min, 1 h ban, table
  `f2b-seafile`.
- `karakeep`: parses `karakeep.log` for failed `POST /api/auth/sign-in/email`
  (401), 10 failures / 10 min, 1 h ban, table `f2b-karakeep`.
- Docker DNATs 443 to the Caddy container, so an input-chain ban would never
  see the traffic; the `*-nftables` actions hook `nftables` `forward` at
  priority -10 in their own tables and drop both TCP and UDP
  (`meta l4proto { tcp, udp }`), so HTTP/3/QUIC cannot bypass a ban. Their
  `[Init?family=inet6]` sections create paired IPv6 sets/rules on demand, so
  IPv4 and IPv6 bans both work (verified with TEST-NET ban/unban for each
  jail). The Immich/Seafile/Karakeep jails reuse `caddy-auth-nftables` with
  per-jail `name`/`table` overrides.

```sh
sudo install -m 644 host/fail2ban/filter.d/caddy-opencode.conf /etc/fail2ban/filter.d/
sudo install -m 644 host/fail2ban/action.d/opencode-nftables.conf /etc/fail2ban/action.d/
sudo install -m 644 host/fail2ban/jail.d/opencode.conf /etc/fail2ban/jail.d/
sudo fail2ban-regex /var/lib/docker/volumes/edge_access-logs/_data/opencode.log \
  /etc/fail2ban/filter.d/caddy-opencode.conf
# Restart (not just reload) after action.d changes so the action file is reread.
sudo systemctl restart fail2ban
sudo fail2ban-client status opencode
```

The jail reads `/var/lib/docker/volumes/edge_access-logs/_data/opencode.log`;
update the path if the Compose project or volume name changes. To prove the
ban path, ban a TEST-NET address and inspect the table, then unban:

```sh
sudo fail2ban-client set opencode banip 192.0.2.123
sudo nft list table inet f2b-opencode
sudo fail2ban-client set opencode unbanip 192.0.2.123
```

### Firewall and updates

- ufw: default deny incoming; 22/80/443 open; 4096 only from the proxy's
  static edge address `172.20.0.250`.
- `unattended-upgrades` is enabled. Edge was updated and rebooted on
  2026-12-17: kernel 6.12.122, Docker 29.10.2, containerd 2.4.3; no reboot is
  pending.
- A reboot drops every site and kills the opencode agent; schedule it, do not
  treat it as a no-op. Confirm with `test -f /var/run/reboot-required`.

## Proxy

- Caddy and GoAccess are pinned by tag and digest. The scheduled
  `pin-edge-images.yml` workflow opens digest-bump PRs; CI validates, and
  `edge-deploy.timer` applies a merge within five minutes. Caddy is the only
  public listener.
- Caddy runs read-only, `cap_drop: ALL` + `NET_BIND_SERVICE`,
  `no-new-privileges`; the admin API listens on `127.0.0.1:2019` inside the
  container; secrets live outside the repo and the mounted tree.
- TLS 1.2+ only (TLS 1.1 is rejected), HSTS, `nosniff`, referrer policy, and
  no `Server` header on platform hostnames. Platform-owned hosts also send
  `X-Frame-Options: DENY`, a `frame-ancestors 'none'` CSP alongside any app CSP,
  and `Permissions-Policy: camera=(), microphone=(), geolocation=()`
  (`platform_headers`). Customer custom domains (`*`) get no HSTS and
  `*.nohonu.com` customer subdomains get no framing denial, because customer
  pages may need to be embedded; this is an accepted limitation.
- Custom domains are issued on demand only after the backend approves the
  name, so the proxy cannot be made to mint certificates for arbitrary hosts.
- Access logs drop query strings, and Caddy redacts `Authorization`, `Cookie`
  and `Set-Cookie` by default.
- Public apps each live on their own compose default network; the proxy is the
  only container attached to all of them (`unrom_default`, `nohonu_default`,
  `namecada_default`, `veodee_default`, `umami_default`, `hardvoxel_default`,
  `analytics_default`, `karakeep_default`, `opencode_default`), so a
  compromised app cannot reach its neighbours. The shared `edge` network
  carries only Caddy; app containers never join it. Private stacks stay on
  `docker_web`, joined only by the proxy. `bin/monitor.sh` alerts if any
  non-Caddy container appears on `edge`.

## Accepted by design

**opencode is a privileged agent, but contained and no longer root-equivalent.**
It runs in a hardened container as uid/gid `1001:1001` with `cap_drop: ALL`,
`no-new-privileges`, read-only root, tmpfs `/tmp` and `/dev/shm`, no Docker
socket, no host namespaces, and no bind mount outside `/home/opencode` (mode
`700`). Caddy reaches it as `opencode:4096` only over `opencode_default`; it
publishes no host port and the old host-gateway ufw rule is removed. Its blast
radius is `/home/opencode`: repos, toolchains and OpenCode model-provider auth.
The GitHub PAT and SSH client keys were removed; only the model auth and the
public vhost Basic-auth password remain as credentials. Treat the public vhost
as a privileged console: TLS, a 48-character Basic-auth password, and the
fail2ban jail protect it; there is no MFA. A separate VM would add a kernel
boundary if stronger containment is needed.

### App-auth exceptions

Immich, Seafile, Karakeep and opencode keep their own authentication instead of
Caddy `forward_auth`: forward-auth requires an Authelia browser session cookie
and breaks native clients and API sync (Immich mobile, Seafile desktop/mobile
clients, Karakeep, opencode desktop/mobile/TUI).

Accepted compensating controls: TLS only, `noindex` headers where configured,
a fail2ban jail for each app's failed-login path (10 failures / 10 min → 1 h
ban; tables `f2b-immich`, `f2b-seafile`, `f2b-karakeep`, `f2b-opencode`),
per-app compose network isolation (only Caddy joins each app network),
`DISABLE_SIGNUPS=true` on Karakeep and strong per-app credentials. None of
these four has MFA today.

If we revisit this, the client-compatible options are: Immich OIDC via Authelia
or passkeys; Karakeep generic OAuth/OIDC via Authelia; Seafile CE
`ENABLE_TWO_FACTOR_AUTH` (TOTP) or OAuth2. opencode has no OIDC/MFA-capable
client path and remains Basic auth + fail2ban + container isolation. Revisit
if an app gains a compatible MFA flow or exposure changes.

## App updates

`freshdock` was removed on 2026-11-23. The containers were deleted and each
stack's versioned `compose.override.yaml` disables its profile. Updates for the
stateless stacks (`unrom`, `namecada`, `veodee`) now come from
`systemd/edge-apps.timer` → `bin/app-deploy.sh`: a normal host script using the
docker CLI, with no container holding the Docker socket. It pulls the repo and
images, recreates health-gated, and alerts. A failed apply retags the previous
images, rolls the compose commit back, and freezes the stack until
`~/.cache/edge-apps/frozen-<stack>` is removed. `nohonu` and `umami` stay manual
because upgrades can migrate data.

Stateless production images (`unrom`, `namecada`, `veodee`, `analytics`) are
pinned by immutable commit tag and digest. Their CI workflows open digest-bump
PRs after publishing, and `edge/.github/workflows/pin-analytics.yml` polls the
analytics image; `edge-apps.timer` applies only reviewed merges and remains
health-gated. `nohonu` and `umami` remain manual stateful stacks.

## Known risks, ranked

1. **CSP allowances on complex UIs.** Every platform host now sends a
   `Content-Security-Policy`; Authelia/hardvoxel/unrom/veodee have app-specific
   policies, while Immich, Karakeep, Seafile, Umami, analytics, Doku, Kuma,
   Beszel, Nohonu and the GoAccess report have conservative policies matching
   their current resource needs. Several authenticated web apps still require
   `'unsafe-inline'` (and some `'unsafe-eval'`) for their frameworks, so those
   policies restrict external script origins, framing and plugins rather than
   inline script execution. Tighten further with report-only testing if an app
   can drop those allowances. Customer custom domains and `*.nohonu.com`
   intentionally omit framing denial.
2. **Reboot pending** for kernel 6.12.118 (see above).

## Verify

```sh
sudo sshd -T | grep -E '^(permitrootlogin|passwordauthentication|allowtcpforwarding|x11forwarding)'
sudo fail2ban-client status
sudo fail2ban-client status opencode
sudo nft list table inet f2b-opencode
sudo ufw status verbose
apt list --upgradable
test -f /var/run/reboot-required && echo reboot-pending
```
