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
- `AllowTcpForwarding local` — keeps the documented opencode `LocalForward`,
  drops remote forwards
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
  no `Server` header on platform hostnames. Customer domains deliberately get
  no HSTS.
- Custom domains are issued on demand only after the backend approves the
  name, so the proxy cannot be made to mint certificates for arbitrary hosts.
- Access logs drop query strings, and Caddy redacts `Authorization`, `Cookie`
  and `Set-Cookie` by default.
- Public apps each live on their own compose default network; the proxy is the
  only container attached to all of them (`unrom_default`, `nohonu_default`,
  `namecada_default`, `veodee_default`, `umami_default`, `hardvoxel_default`,
  `analytics_default`, `karakeep_default`), so a compromised app cannot reach
  its neighbours. The shared `edge` network carries only Caddy (and the host
  gateway route for opencode); app containers never join it. Private stacks
  stay on `docker_web`, joined only by the proxy. `bin/monitor.sh` alerts if
  any non-Caddy container appears on `edge`.

## Accepted by design

**opencode is a privileged agent, but no longer root-equivalent.** It runs as
the dedicated `opencode` user (no sudo, not in the `docker` group), with its
home `/home/opencode` at mode `700`. It cannot read `/home/debian`, `/etc/edge`,
`/srv/edge`, or the Docker socket. Its blast radius is its own home: repos,
toolchains, provider credentials, `gh_token`, and client SSH keys. Treat the
public vhost as a privileged console: TLS, a required `X-OC-Key` header checked
by Caddy (value in `/etc/edge/edge.env`, redacted from access logs), a
48-character Basic-auth password, and the fail2ban jail protect it. This is
still two shared secrets rather than MFA; stronger containment would move the
agent into its own container or VM with narrowly scoped credentials.

Public app containers run on separate networks and cannot reach opencode: ufw
allows `172.20.0.250` (the proxy) to port 4096 only.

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

1. **`logs.unrom.com` 401s are outside fail2ban.** That site has no access log
   (it would duplicate the report), so its Basic auth is unthrottled. The
   report is low value; revisit if it starts getting hit.
2. **No CSP or `X-Frame-Options`.** HSTS, `nosniff` and the referrer policy are
   set. CSP is app-specific, and framing headers are unsafe to apply to
   customer domains.
3. **Reboot pending** for kernel 6.12.118 (see above).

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
