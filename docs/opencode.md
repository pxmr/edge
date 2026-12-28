# opencode

The coding agent on `metal`, published as `opencode.prmcn.dynv6.net`.

Status: **live, hardened container** from `stacks/opencode/compose.yaml` on
its own `opencode_default` network, joined only by Caddy. The old host
`opencode.service` must stay stopped/disabled: two OpenCode processes on one
SQLite database corrupt it.

## Shape

```
phone / desktop app / TUI
        │  https, Basic auth (user "opencode")
        ▼
Caddy  opencode.prmcn.dynv6.net          sites/opencode.caddyfile
        │  reverse_proxy opencode:4096 on opencode_default
        ▼
container opencode                       opencode:4096
        │  uid 1001, cap_drop ALL, read-only root, no host namespaces
        │  bind mount /home/opencode:/home/opencode
        └─ repos, tools, provider credentials, sessions
```

DNS: each `*.prmcn.dynv6.net` hostname used by the proxy has an explicit A
record to this host's public IP. Caddy issues one certificate per name via
HTTP-01 and renews it. Clients should use `opencode.prmcn.dynv6.net` directly;
do not add redirect aliases, since redirects can drop the `Authorization`
header.

## Container pieces

- `stacks/opencode/compose.yaml` — project `opencode`, container `opencode`,
  network `opencode_default`.
- `stacks/opencode/Dockerfile` — Debian 13 slim (digest-pinned) plus common
  CLI tools and the `opencode` uid/gid 1001 user. The binary and toolchains live
  in `/home/opencode` and are bind-mounted read-write into the container.
- `/home/opencode` — mode `700`, owner `1001:1001`; holds the 10 git repos,
  `.local/opt` toolchains, `.opencode/bin/opencode`, `.config/opencode`
  (skills, `opencode.jsonc`), `.local/share/opencode` (SQLite sessions and
  model-provider auth) and shell state. The GitHub PAT and SSH client keys were
  intentionally removed; no GitHub push/pull credentials live on the VPS.
- `/etc/edge/opencode.env` — `debian:debian` `600`; supplied as the container
  env file (the entrypoint exits if `OPENCODE_PASSWORD` is empty).
- Container hardening: non-root `1001:1001`, `cap_drop: ALL`,
  `no-new-privileges`, read-only root with tmpfs `/tmp` and `/dev/shm`,
  `init: true`, pids limit, 24 GiB memory cap, no Docker socket, no host PID or
  network namespace and no bind mount outside `/home/opencode`.
- Network: only Caddy joins `opencode_default`; the container publishes no
  host port and the former ufw host-gateway rule for `172.20.0.1:4096` is
  removed.

The old `/etc/systemd/system/opencode.service` is disabled and stopped. Keep
the host `opencode` user/home as the data volume; the CLI's implicit background
service is still disabled (`opencode service set disabled true`).

## Secrets

`/etc/edge/opencode.env`, `600 debian:debian`, one line:

```
OPENCODE_PASSWORD=…
```

Read by Compose as the container env file; never copied into the repo or the
image. `opencode auth import` puts provider credentials in the agent's own
store under `/home/opencode/.local/share/opencode`, `600`.

Rotate:

```sh
NEW=$(openssl rand -hex 24)
sudo sed -i "s|^OPENCODE_PASSWORD=.*|OPENCODE_PASSWORD=$NEW|" /etc/edge/opencode.env
cd /srv/edge/stacks/opencode
sudo docker compose up -d --force-recreate --wait opencode
```

Rotation invalidates every paired client (app profiles, browser cookies).

## Connecting a client

Manual entry, which is what the app stores:

```
URL       https://opencode.prmcn.dynv6.net
Username  opencode
Password  the value in /etc/edge/opencode.env
```

`opencode pair` refuses to run against a standalone server ("Pairing requires
the background service"), but the endpoint behind it is served here, so a
one-time link can be minted directly:

```sh
PW=$(sudo sed -n 's/^OPENCODE_PASSWORD=//p' /etc/edge/opencode.env)
C=$(curl -s -X POST -u "opencode:$PW" https://opencode.prmcn.dynv6.net/api/pair | jq -r .code)
echo "https://opencode.prmcn.dynv6.net/auth/connect/$C"
```

Codes are single-use and expire in five minutes.

## Operations

This is a stateful manual stack (not `edge-apps.timer`). Back up at least
`/home/opencode/.local/share/opencode` and `/home/opencode/.config/opencode`
before recreating, with the container stopped so SQLite is consistent.

```sh
cd /srv/edge/stacks/opencode
sudo docker compose up -d --build --wait
sudo docker compose logs --tail 50 opencode
sudo docker compose ps
```

If rolling back to the host service, stop the container first, then re-enable
`opencode.service`; never run both.

## Verifying

```sh
PW=$(sudo sed -n 's/^OPENCODE_PASSWORD=//p' /etc/edge/opencode.env)
curl -s -o /dev/null -w '%{http_code}\n' -u "opencode:$PW" https://opencode.prmcn.dynv6.net/api/info   # 200
curl -s -o /dev/null -w '%{http_code}\n' https://opencode.prmcn.dynv6.net/api/info                     # 401
curl -s -o /dev/null -w '%{http_code}\n' http://<public-ip>:4096/api/info                              # timeout
sudo docker inspect opencode --format '{{.State.Status}} {{.State.Health.Status}}'
sudo docker inspect opencode --format '{{json .HostConfig.ReadonlyRootfs}} {{json .HostConfig.CapDrop}}'
sudo ss -ltn | grep 4096                                                                              # no host listener
```

## Known gaps

- **One shared secret gates a shell.** TLS, a 48-character Basic-auth password
  and the fail2ban jail protect the console; there is no MFA or per-device
  revocation beyond rotating the password. A custom-header extra gate broke the
  desktop UI/browser pairing (clients cannot set custom headers), so it was
  reverted.
- **Model provider auth remains.** `/home/opencode` contains the repos and
  toolchains plus OpenCode's model-provider auth (and the server Basic-auth
  password is in the container env). GitHub PATs and SSH client keys are
  removed; the local clones are no longer push/pull capable.
- **The container shares the host kernel.** It prevents host namespace/filesystem
  access and removes the host-gateway route, but a kernel escape would reach
  host credentials; a separate VM with scoped credentials is the stronger
  option if needed.
- **SSE and long tool calls** mean reloads and deploys should use Caddy's
  `grace_period` (already set globally) rather than restarting Caddy mid-run.
