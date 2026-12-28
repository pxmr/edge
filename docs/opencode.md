# opencode

The coding agent on `metal`, published as `opencode.prmcn.dynv6.net`.

Status: **live, host process under systemd** — deliberately not a container on
`edge`. This is the one route in this repository whose upstream is not a
service name on the `edge` network, and the reason is in "Why not a container".

## Shape

```
phone / desktop app / TUI
        │  https, X-OC-Key header + Basic auth (user "opencode")
        ▼
Caddy  opencode.prmcn.dynv6.net          sites/opencode.caddyfile
        │  401 unless X-OC-Key matches OPENCODE_GATE_KEY
        │  reverse_proxy 172.20.0.1:4096
        ▼
host   opencode.service (systemd)       172.20.0.1:4096
        │
        └─ repos, tools, provider credentials, sessions
```

DNS: each `*.prmcn.dynv6.net` hostname used by the proxy has an explicit A
record to this host's public IP. Caddy issues one certificate per name via
HTTP-01 and renews it. Clients must send the `X-OC-Key` header on every
request; Caddy rejects missing or wrong values with 401 before proxying (the
header is redacted in access logs). Use `opencode.prmcn.dynv6.net` directly; do
not add redirect aliases, since redirects can drop the header or `Authorization`.

## Why not a container

The agent needs the host's repositories and the host's toolchain, and it is the
thing that edits code, so putting it behind a bind mount bought nothing. The
trade-off is explicit: this vhost points at the bridge gateway, which is why
the ufw rule below exists. If it ever moves into a container on `edge`, delete
`172.20.0.1:4096` here in favour of `opencode:4096` and drop the ufw rule.

## Host pieces

`/etc/systemd/system/opencode.service`, enabled at boot:

```ini
[Unit]
Description=OpenCode server
After=network-online.target docker.service
Wants=network-online.target

[Service]
Type=simple
User=opencode
Group=opencode
WorkingDirectory=/home/opencode
EnvironmentFile=/etc/opencode/server.env
ExecStart=/home/opencode/.opencode/bin/opencode serve --hostname 172.20.0.1 --port 4096 --print-logs
Restart=always
RestartSec=3
MemoryMax=24G

NoNewPrivileges=yes
CapabilityBoundingSet=
AmbientCapabilities=
ProtectSystem=full
ProtectHome=no
PrivateTmp=yes
PrivateDevices=yes
ProtectKernelTunables=yes
ProtectKernelModules=yes
ProtectControlGroups=yes
RestrictSUIDSGID=yes
RestrictRealtime=yes
LockPersonality=yes
RestrictAddressFamilies=AF_UNIX AF_INET AF_INET6
SystemCallArchitectures=native

[Install]
WantedBy=multi-user.target
```

The agent runs as the dedicated unprivileged `opencode` user (no sudo, not in
the `docker` group), with its own home at `/home/opencode`; `/home/debian`,
`/etc/edge`, `/srv/edge` and the Docker socket are not readable. The unit
sandbox keeps `/etc`, `/usr` and `/boot` read-only so a bad command cannot
brick boot or SSH.

Firewall, scoped to the proxy's static edge address only:

```sh
ufw allow from 172.20.0.250 to any port 4096 proto tcp comment 'opencode via edge proxy'
```

Two opencode processes on one SQLite database corrupt it, so the CLI's implicit
background service is disabled here:

```sh
opencode service set disabled true
```

## Secrets

`/etc/opencode/server.env`, `600 root`, one line:

```
OPENCODE_PASSWORD=…
```

Read by systemd, never by the repo, never in `ExecStart` (no `ps` leak).
`opencode auth import` puts provider credentials in the agent's own store under
`~/.local/share/opencode`, `600`.

The Caddy header gate value lives in `/etc/edge/edge.env`, `600 debian`,
under `OPENCODE_GATE_KEY=…` (see `.env.example`). Caddy substitutes it into the
Caddyfile at load/reload; it is never committed and is redacted from access
logs.

Rotate the Basic-auth password:

```sh
NEW=$(openssl rand -hex 24)
sudo sed -i "s|^OPENCODE_PASSWORD=.*|OPENCODE_PASSWORD=$NEW|" /etc/opencode/server.env
sudo systemctl restart opencode
```

Rotate the header gate and recreate Caddy so the container gets the new env:

```sh
NEW=$(openssl rand -hex 32)
sudo sed -i "s|^OPENCODE_GATE_KEY=.*|OPENCODE_GATE_KEY=$NEW|" /etc/edge/edge.env
cd /srv/edge && sudo docker compose up -d --force-recreate --wait caddy
```

Both rotations invalidate every configured client (app profiles, browser
cookies).

## Connecting a client

Manual entry, which is what the app stores (the desktop/mobile app supports
custom headers and Basic-auth credentials):

```
URL       https://opencode.prmcn.dynv6.net
Username  opencode
Password  the value in /etc/opencode/server.env
Header    X-OC-Key: the value in /etc/edge/edge.env
```

`opencode pair` refuses to run against a standalone server ("Pairing requires
the background service"), but the endpoint behind it is served here. A
one-time response can be minted directly, but opening the resulting link in a
plain browser fails the header gate; use the app's custom-header config or
the SSH tunnel below:

```sh
PW=$(sudo sed -n 's/^OPENCODE_PASSWORD=//p' /etc/opencode/server.env)
KEY=$(sudo sed -n 's/^OPENCODE_GATE_KEY=//p' /etc/edge/edge.env)
C=$(curl -s -X POST -H "X-OC-Key: $KEY" -u "opencode:$PW" \
  https://opencode.prmcn.dynv6.net/api/pair | jq -r .code)
echo "https://opencode.prmcn.dynv6.net/auth/connect/$C"
```

Codes are single-use and expire in five minutes.

Desktop, over SSH instead of the public hostname:

```
Host metal
    LocalForward 4096 172.20.0.1:4096
```

then `OPENCODE_PASSWORD=… opencode --server http://127.0.0.1:4096`.

## Verifying

```sh
PW=$(sudo sed -n 's/^OPENCODE_PASSWORD=//p' /etc/opencode/server.env)
KEY=$(sudo sed -n 's/^OPENCODE_GATE_KEY=//p' /etc/edge/edge.env)
curl -s -o /dev/null -w '%{http_code}\n' -H "X-OC-Key: $KEY" -u "opencode:$PW" https://opencode.prmcn.dynv6.net/api/info   # 200
curl -s -o /dev/null -w '%{http_code}\n' -u "opencode:$PW" https://opencode.prmcn.dynv6.net/api/info                      # 401 (gate)
curl -s -o /dev/null -w '%{http_code}\n' -H "X-OC-Key: $KEY" https://opencode.prmcn.dynv6.net/api/info                    # 401 (Basic auth)
curl -s -o /dev/null -w '%{http_code}\n' https://opencode.prmcn.dynv6.net/                                             # 401 (gate)
curl -s -o /dev/null -w '%{http_code}\n' http://<public-ip>:4096/api/info                                             # timeout
systemd-analyze security opencode | tail -1                                                                           # 4.3 OK
sudo ss -ltn | grep 4096                                                                                              # 172.20.0.1:4096 only
```

## Known gaps

- **Two shared secrets gate a shell.** The `X-OC-Key` header and the Basic-auth
  password are independent, but there is still no MFA or per-device revocation
  beyond rotating both. Stronger containment would run the agent in its own
  container or VM with narrowly scoped credentials.
- **SSE and long tool calls** mean reloads and deploys should use Caddy's
  `grace_period` (already set globally) rather than restarting Caddy mid-run.
