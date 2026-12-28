# edge — shared reverse proxy

Caddy is the single entry point for this host. It owns `:80`/`:443`, terminates
TLS automatically (Let's Encrypt), and routes by hostname.

```
                    :80 / :443
                        │
              ┌─────────▼──────────┐
              │   edge (Caddy)     │
              │   network: edge    │
              └─┬─────┬─────┬────┬─┘
                │     │     │    │
  nohonu.com ───┘     │     │    └── stats.unrom.com → umami:3000
  *.nohonu.com        │     │
  custom domains      │     └─────── veodee.com → veodee:80
                      └───────────── unrom.com → unrom-web:3001
                                                 unrom-api:3000
```

Each app currently runs in its own repo and stack on its own per-app network;
only Caddy joins them all. The shared `edge` network is for Caddy's static
address and the host-gateway route to opencode. The apps do not know about each
other; only this proxy knows them all.

## Deployment source of truth

This repository is the intended source of truth for the whole host deployment,
not just Caddy. That is not true yet: the application stacks are still deployed
from `/srv/<app>` separately.

The target layout, current inventory, migration checklist and known risks are
in [`docs/deployment.md`](docs/deployment.md). Umami's compose file, retention
job and pinned image digests are versioned under
[`stacks/umami/`](stacks/umami/); the live host still runs from `/srv/umami`
and hand-installed copies of the systemd units.

## Current routes

| Hostname          | Upstream                                                      |
| ----------------- | ------------------------------------------------------------- |
| `nohonu.com`      | `/api/*` → `nohonu-backend:8080`, else `nohonu-web:80`        |
| `www.nohonu.com`  | 301 → `nohonu.com`                                            |
| `*.nohonu.com`    | `nohonu-backend:8080` (wildcard cert, DNS-01 via OVH)         |
| custom domains    | `nohonu-backend:8080` (on-demand cert, gated by the backend)  |
| `unrom.com`       | `/api` and `/api/*` → `unrom-api:3000`, else `unrom-web:3001` |
| `www.unrom.com`   | 301 → `unrom.com`                                             |
| `veodee.com`      | `veodee:80`                                                   |
| `www.veodee.com`  | 301 → `veodee.com`                                            |
| `namecada.com`    | `namecada:80` (static download page)                          |
| `www.namecada.com`| 301 → `namecada.com`                                          |
| `hardvoxel.com`   | `hardvoxel-web:3000` (`noindex`)                              |
| `www.hardvoxel.com` | 301 → `hardvoxel.com`                                        |
| `stats.unrom.com` | public collector paths only (`/script.js`, `/recorder.js`, `/api/send`, `/api/record`) → `umami:3000`; other paths 404 (`noindex`) |
| `umami.prmcn.dynv6.net` | `umami:3000`, Authelia forward_auth (`noindex`)              |
| `logs.unrom.com`  | static `stats-report` volume, basic auth (`noindex`)          |
| `auth.prmcn.dynv6.net` | `authelia:9091` (SSO + MFA portal)                            |
| `analytics.prmcn.dynv6.net` | `analytics:8787`, Authelia forward_auth (`noindex`)        |
| `immich.prmcn.dynv6.net` | `immich-server:2283`, Immich's own auth (`noindex`)             |
| `seafile.prmcn.dynv6.net` | `seafile:80` + `/socket.io/*` / `/sdoc-server/*` → `seadoc:80`, Seafile's own auth |
| `doku.prmcn.dynv6.net` | `doku:9090`, Authelia forward_auth (`noindex`)                 |
| `beszel.prmcn.dynv6.net` | `beszel:8090`, Authelia forward_auth (`noindex`)               |
| `uptime-kuma.prmcn.dynv6.net` | `uptime-kuma:3001`, Authelia forward_auth (`noindex`)          |
| `opencode.prmcn.dynv6.net` | `172.20.0.1:4096` — host process, `X-OC-Key` header gate + agent Basic auth ([docs](docs/opencode.md)) |
| `karakeep.prmcn.dynv6.net` | `karakeep:3000`, Karakeep's own auth (`noindex`) |

Which hostname belongs to which tenant is decided by the nohonu backend from
the `Host` header. The proxy only maps names to services.

## Layout

```
Caddyfile              global options + imports
caddy-policy.json      declarative routing/auth/upstream/redirect/log/TLS policy
Dockerfile             caddy:2 pinned by digest, built with the OVH DNS plugin
compose.yaml           the Caddy service (project name: edge)
sites/<app>.caddyfile  generated site blocks (do not edit directly)
snippets/*.caddyfile   shared snippets, imported into every site
stacks/umami/          versioned Umami compose + retention job (applied manually)
docs/deployment.md     target host deployment model and migration checklist
docs/opencode.md       the opencode host process and its route
docs/security.md       host baseline, fail2ban jail and known risks
docs/architecture-model.md  structural invariants checked by bin/architecture_model.py
host/                  sshd, fail2ban, apt, journald and docker host defaults
systemd/               edge-monitor, edge-deploy, edge-apps, edge-alert, edge-cleanup units
monitor.env.example    alert destination template (copy to /etc/edge/monitor.env)
.github/workflows/pin-edge-images.yml  scheduled Caddy/GoAccess digest PRs
bin/deploy.sh          pull, validate, reload-or-recreate, smoke, rollback
bin/validate.sh        Caddyfile + compose validation (used by deploy and CI)
bin/caddy_render.py    render sites/*.caddyfile from caddy-policy.json
bin/caddy_policy.py    compiled Caddy host/path/auth/upstream/log/TLS checker
bin/architecture_model.py  structural compose/fail2ban/deploy state model
bin/caddy_integration_test.py  real-Caddy + mock-upstream routing/auth suite
bin/caddy_drift_check.py  live Caddy config vs compiled repo/policy drift check
bin/public_conformance.py  external DNS/TLS/auth/redirect/fingerprint probes
bin/caddy_symbolic_check.py  Z3 path-partition/redirect proof checks
bin/smoke.sh           every public host must answer over HTTPS
bin/health.sh          deep upstream checks, reported but never a deploy gate
bin/monitor.sh         scheduled smoke + health + certificate checks, with alerts
bin/app-deploy.sh      pull and health-gate the stateless app stacks
bin/cleanup.sh         weekly Docker cache, APT and journal cleanup
bin/alert.sh           post a failed systemd unit to the alert webhook
.env.example           OVH credentials template (never commit real values)
```

`Caddyfile` imports everything in `snippets/` then everything in `sites/`.
`caddy-policy.json` is the source of truth for host routing, auth, upstreams,
path rules, logs, redirects and response headers. Render the site files with
`python3 bin/caddy_render.py` after changing the manifest; `bin/validate.sh`
fails if `sites/` is stale or hand-edited.

## Host prerequisites

- Docker Engine + Compose v2.24 or newer (the compose file uses
  `env_file: required: false`).
- The shared network, created once per host:

  ```sh
  docker network create --subnet 172.20.0.0/16 edge
  ```

  Pin the subnet: `sites/opencode.caddyfile` proxies to the bridge gateway
  (`172.20.0.1:4096`) and the host firewall allows only `172.20.0.0/16`. A
  plain `docker network create edge` can pick a different range on a new host,
  which silently breaks that route and its ufw rule.

- OVH API credentials for the `*.nohonu.com` wildcard certificate, stored
  outside the repo with mode 600:

  ```sh
  sudo install -D -m 600 -o "$USER" -g "$(id -gn)" .env.example /etc/edge/edge.env
  # then fill in OVH_APPLICATION_KEY, OVH_APPLICATION_SECRET, OVH_CONSUMER_KEY
  ```

  The file is optional in `compose.yaml`: without it the stack still starts,
  but the wildcard certificate cannot be issued or renewed.

## Deploy

```sh
bin/deploy.sh
```

The script is safe to run repeatedly and safe to interrupt, but never runs two
deploys at once (it takes a `flock` outside the work tree). It refuses to start
if the work tree has uncommitted changes, because rollback resets `--hard`.
What it does:

1. `git pull --ff-only` and stops if nothing changed.
2. If any changed file is under `sites/`, `snippets/`, or is the `Caddyfile`
   itself, and the container is running, it reloads in place: zero downtime,
   connections drained over the 10s grace period.
3. Rebuilds when the `Dockerfile` changed. It recreates
   (`docker compose up -d --wait`) when `compose.yaml` changed, no container is
   running, or `snippets/logging.caddyfile` changed — Caddy applies log-writer
   options to an existing file only on a restart, not a reload.
4. Validates first (`bin/validate.sh`); a validation or apply failure resets to
   the previous commit and re-applies it.
5. Runs smoke (`bin/smoke.sh`) and the deep upstream checks
   (`bin/health.sh`) afterwards. Their failures are warnings, not rollbacks:
   they describe the apps, and an app can be down for reasons no proxy change
   fixes. Caddy's reload is atomic, so a config that did not load never
   replaces the running one.

`edge-deploy.timer` runs the same script every five minutes, so a merged change
is live without a manual deploy. CI validates the pull request first; disable
the timer if you prefer to deploy by hand. `.github/workflows/pin-edge-images.yml`
opens PRs for the pinned Caddy and GoAccess digests; the stateless app image
workflows and `.github/workflows/pin-analytics.yml` open digest-pin PRs for
their stacks, so an image bump is also reviewed before merge.

```sh
sudo install -m 644 systemd/edge-deploy.* systemd/edge-apps.* systemd/edge-alert@.service /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edge-deploy.timer edge-apps.timer
```

Stateless app stacks (unrom, namecada, veodee) are separate:
`edge-apps.timer` runs `bin/app-deploy.sh` every five minutes, pulls their
repos and images, recreates health-gated, and alerts. If an apply fails it
retags the previous images, rolls the compose commit back, and freezes the
stack; a frozen stack is skipped until you fix it and remove
`~/.cache/edge-apps/frozen-<stack>`. `nohonu` and `umami` stay manual because
their upgrades can migrate data. Add a stack to that script when it should
follow the same loop.

A failed edge deploy (validation or apply) triggers `edge-alert@.service`,
which posts to the same webhook; it does not wait for the monitor to notice.

Manual equivalents:

```sh
bin/validate.sh                     # run before merging
docker compose up -d                # first run, or after compose/Dockerfile changes
bin/smoke.sh                        # after any change
bin/health.sh                       # deeper upstream checks (not a gate)
bin/monitor.sh                      # what edge-monitor.timer runs
SMOKE_TARGET=203.0.113.10 bin/smoke.sh   # probe a remote host instead of loopback
```

Docs-only changes still run validation, smoke and the health checks, but they
neither reload nor recreate the proxy, because its config is byte-identical.

CI (`.github/workflows/validate.yml`) runs `docker compose config`, shellcheck
and `bin/validate.sh` with a throwaway auth hash on every pull request. Set
`STATS_AUTH_FILE` to point validation at a test hash when the real
`/etc/edge/stats-auth` is not present.

## Monitoring

`edge-monitor.timer` runs `bin/monitor.sh` every five minutes: `bin/smoke.sh`,
`bin/health.sh`, the Caddy drift check, a certificate-expiry check (14 days by
default), and a local filesystem usage check (85% by default).

```sh
sudo install -m 600 -o "$USER" -g "$(id -gn)" monitor.env.example /etc/edge/monitor.env
$EDITOR /etc/edge/monitor.env
sudo install -m 644 systemd/edge-monitor.service systemd/edge-monitor.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edge-monitor.timer
```

- `ALERT_WEBHOOK_URL` gets a plain-text POST when a check fails. An ntfy topic
  works without an account; any endpoint that accepts a text body works.
- `MONITOR_PING_URL` is a Healthchecks.io ping URL. It is called on success, so
  the service alerts when the host or its network dies and pings stop.
- `MONITOR_DISK_PERCENT` sets the local filesystem alert threshold (default 85).
- A timer that runs on the host cannot report the host being down by itself.
  Add an external uptime check (Healthchecks.io, UptimeRobot, another host) for
  `nohonu.com` and `unrom.com` with TLS-expiry monitoring as the backstop.

## Host cleanup

Recurring caches stay bounded without manual pruning:

```sh
# APT: do not keep .deb archives; unattended-upgrades removes old kernels.
sudo install -D -m 644 host/apt/99-edge-clean /etc/apt/apt.conf.d/99-edge-clean
# journald: cap the journal at 200M (99- so it wins over later/other drop-ins).
sudo install -D -m 644 host/systemd/journald.conf.d/99-edge.conf \
  /etc/systemd/journald.conf.d/99-edge.conf
sudo systemctl restart systemd-journald
# Docker: default container log rotation (already present on the live host;
# restart docker only on a new install or after changing this file).
sudo install -D -m 644 host/docker/daemon.json /etc/docker/daemon.json
# Weekly Docker cache/unused-image prune + apt autoremove/clean + journal vacuum.
sudo install -m 644 systemd/edge-cleanup.service systemd/edge-cleanup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now edge-cleanup.timer
```

`edge-cleanup.timer` runs Sunday at 04:00 server time (with a random delay) and
removes unused Docker images/cache older than seven days. It never prunes
volumes, containers or images still used by a container. The first run can be
triggered with `sudo systemctl start edge-cleanup.service`; results go to
`journalctl -u edge-cleanup.service`.

## Adding an app

1. Add the host entry under `hosts` in `caddy-policy.json` (`kind`, `auth`,
   `upstreams`/`paths`, `log`, headers/encode as needed), list it in `sites`,
   and add external probe fingerprints under `external_probes`.
2. Run `python3 bin/caddy_render.py` to regenerate `sites/<app>.caddyfile`,
   and `bin/validate.sh` to compile and check it.
3. Add every new public hostname to `HOSTS` in `bin/smoke.sh`.
4. Point the domain's DNS at this host; Caddy provisions the certificate.
5. `bin/deploy.sh`.

The app stack joins the network as external, and needs no host ports:

```yaml
networks:
  edge:
    external: true
    name: edge
```

A `127.0.0.1:PORT` bind is redundant once the service is on `edge`, and it can
hide routing mistakes.

## Adding a host

```sh
git clone https://github.com/pxmr/edge.git /srv/edge
cd /srv/edge
docker network create --subnet 172.20.0.0/16 edge
sudo install -D -m 600 -o "$USER" -g "$(id -gn)" .env.example /etc/edge/edge.env
$EDITOR /etc/edge/edge.env
# Report password for logs.unrom.com (see "Traffic logs")
docker run --rm -it caddy:2.11.9-alpine@sha256:003a97808e781aa9f7e75cc2f43d34d461099031faf5e20faefb9f61126836f0 caddy hash-password | sudo tee /etc/edge/stats-auth >/dev/null
sudo chmod 600 /etc/edge/stats-auth
# /etc/edge/stats-auth is required: Caddy will not load the config without it.
docker compose up -d --build
bin/smoke.sh
bin/health.sh
```

Then add each app's stack on the same host and point DNS at it. Hosts are
independent: there is no shared state between them beyond DNS.

## Operations

```sh
docker compose ps                    # health of the proxy
docker logs -f edge-caddy-1          # Caddy's stdout/stderr
docker compose exec caddy caddy reload --address 127.0.0.1:2019 \
  --config /etc/caddy/Caddyfile --adapter caddyfile
```

- The admin API listens on `127.0.0.1:2019` **inside the container**, so it is
  reachable from Caddy's own network namespace only, not from apps or the host.
- Certificates and ACME state live in the `caddy-data` volume; the `caddy-config`
  volume holds runtime config. Both survive recreates.
- The healthcheck queries the admin API, so a config that loads but wedges the
  server shows as unhealthy.
- Caddy needs `:80` for ACME HTTP-01 and redirects; keep it open even though
  every site is HTTPS-only.

## Traffic logs

Caddy writes no access log unless a site asks for one, so `snippets/logging.caddyfile`
is imported per site as `import logging <name>`. Each site gets its own
`/var/log/caddy/<name>.log`: JSON, one line per request, nothing sampled or
filtered (query strings excepted — they are dropped so tokens never hit disk).

- **Coverage.** Platform hostnames only: `unrom`, `nohonu`, `veodee`, `namecada`.
  The `*.nohonu.com` block and the `https://` catch-all serve other
  people's sites, and `stats.unrom.com` would duplicate Umami's own data, so they
  are excluded.
- **Retention.** Up to 30 days by age (`roll_keep_for 720h`), bounded per site
  by `roll_size 20MiB` and `roll_keep 30`: at most about 620MiB per site and
  ~5.6GiB across the nine logged hosts. Quiet sites keep 30 daily files; busy
  sites roll sooner and retain fewer days.
- **Why both numbers exist.** Umami only sees clients that run JavaScript, so
  non-JS bots are invisible and headless browsers count as humans. The access
  log is the complete request stream; the two numbers are never summed.

The report is generated, not live:

```sh
docker compose --profile stats up -d          # start the report generator
docker compose logs -f goaccess               # parse errors land here
```

`goaccess` runs `--log-format=CADDY` over `/logs/*.log` every five minutes and
writes `index.html` to the `stats-report` volume, which Caddy serves at
`logs.unrom.com` behind basic auth.

- Country and ASN panels stay empty until MaxMind databases are mounted; add
  `GeoLite2-City.mmdb` / `GeoLite2-ASN.mmdb` and pass `--geoip-database`.
- Before deploying, point DNS for `logs.unrom.com` at this host (Caddy needs a
  certificate for the smoke test) and create `/etc/edge/stats-auth` with a hash
  from `caddy hash-password`.
- The file must be **root-owned**, mode 600. The container drops
  `CAP_DAC_OVERRIDE`, so root inside it cannot read a file owned by another
  user (`open ...: permission denied`).
- **Rotating the password takes a recreate, not a reload.** `{file.*}` is
  resolved when the config is provisioned, and a reload of a byte-identical
  config does not re-provision, so the old hash keeps working. Use
  `docker compose up -d --wait --force-recreate caddy` (a few seconds).
- Adding or removing a site's log file takes effect on reload. Changing the
  rolling options of an existing file requires a restart, so prefer the
  recreate path for those edits.

## Security posture

- Container is `read_only`, `cap_drop: ALL` + `NET_BIND_SERVICE`,
  `no-new-privileges`, with only `Caddyfile`, `sites/`, `snippets/` and the
  report volume mounted read-only. It never sees `.git` or `.env`. The single
  writable mount is `access-logs` (`/var/log/caddy`).
- Secrets come from `/etc/edge/edge.env` (mode 600, outside the repo).
- `security_headers` sends HSTS with `includeSubDomains` for platform-owned
  hostnames.
- `customer_headers` deliberately omits HSTS: we must not make an irreversible
  HTTPS-only commitment on a domain we do not own.
- Custom domains get certificates on demand, and only after the backend
  approves the name via `on_demand_tls` `ask`, so the proxy cannot be made to
  mint certificates for arbitrary domains.

Host-level hardening (SSH, fail2ban, pending updates) and the current risk
register live in [`docs/security.md`](docs/security.md). It also records that
opencode's full host access is deliberate, so the endpoint is treated as a root
console rather than a normal web app.

## Conventions

- One site per file. No cross-site logic; if two sites need the same response
  headers, add a snippet.
- `handle /api/*` preserves the prefix; `handle_path /api/*` strips it. These
  are not interchangeable — check what the upstream expects before copying a
  site block.
- `handle /api/*` does not match bare `/api`. When an app serves an index at
  the bare path, use an explicit matcher such as `@api path /api /api/*`.
- A hostname that is not in `bin/smoke.sh` is not monitored by deploys.
- `.env` and `*.log` are gitignored; never add credentials or generated files.
