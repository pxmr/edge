# Deployment source of truth

Status: **current deployment on `metal`.** Runtime paths keep the `edge` name
(`/srv/edge`, `/etc/edge`, `edge-*` systemd units, Docker project/network names
such as `edge_*`); the repository is `pxmr/infra` and the local checkout is
`/home/p/git/infra`.

This repository owns the deployment layer for the whole host, not just Caddy.
Application source code stays in the application repositories; `infra` owns:

- public hostnames, Caddy configuration and TLS policy
- shared and per-app networks
- pinned image tags/digests
- service definitions, ports, volumes and restart policy
- deployment, rollback, health, cleanup and maintenance jobs
- monitoring and alerting
- secret templates and host secret placement (never real values)

## Current inventory

| Stack      | Location on host                          | Services                                            | Persistent data                                                                 | Secrets / config |
| ---------- | ----------------------------------------- | --------------------------------------------------- | ------------------------------------------------------------------------------- | ---------------- |
| Caddy      | `/srv/edge`                               | `caddy`, `goaccess` (`stats` profile)               | `edge_caddy-data`, `edge_caddy-config`, `edge_access-logs`, `edge_stats-report` | `/etc/edge/edge.env` |
| Authelia   | `/srv/edge/stacks/authelia`               | `authelia`, `redis`                                 | `/srv/authelia/data`, `/srv/authelia/users_database.yml`                        | `/etc/edge/authelia.env` |
| Umami      | `/srv/edge/stacks/umami`                  | `umami`, `db`                                       | `umami_db-data`                                                                 | `/etc/edge/umami.env` |
| unrom      | `/srv/edge/stacks/unrom`                  | `unrom-api`, `unrom-web`                            | none                                                                            | none |
| nohonu     | `/srv/edge/stacks/nohonu`                 | `nohonu-backend`, `nohonu-web`                      | `nohonu_nohonu_data` (`/data`: SQLite DB + sites)                               | none (inline config: `PORT`, `SITES_DIR`, `DATABASE_URL`, `SUBDOMAIN_BASE`, optional `COMMIT_SHA`) |
| veodee     | `/srv/edge/stacks/veodee`                 | `veodee`                                            | none                                                                            | none (static PWA; no env keys) |
| namecada   | `/srv/edge/stacks/namecada`               | `namecada`                                          | none                                                                            | none |
| hardvoxel  | `/srv/edge/stacks/hardvoxel`              | `hardvoxel-web`                                     | none                                                                            | none |
| doku       | `/srv/edge/stacks/doku`                   | `doku`                                              | none (scan cache in tmpfs)                                                      | none |
| beszel     | `/srv/edge/stacks/beszel`                 | `beszel`, `beszel-agent`                            | `beszel_data`, `beszel_agent_data`, `beszel_socket`                             | `/etc/edge/beszel-agent.env` (`KEY` for the agent) |
| uptime-kuma | `/srv/edge/stacks/kuma`                  | `uptime-kuma`                                       | `kuma_data`                                                                     | none |
| seafile    | `/srv/edge/stacks/seafile`                | `seafile`, `seadoc`, `db` (`seafile-mysql`), `redis` | `/opt/seafile-data`, `/opt/seadoc-data`, `/opt/seafile-mysql/db`                | `/etc/edge/seafile.env` |
| immich     | `/srv/edge/stacks/immich`                 | `immich-server`, `immich-machine-learning`, `redis`, `database` (`immich_postgres`) | `/srv/immich/library`, `/srv/immich/postgres`, `/srv/immich/model-cache` | `/etc/edge/immich.env` |
| analytics  | `/srv/edge/stacks/analytics`              | `analytics-app` UI/API                              | `/var/lib/analytics/view/analytics.db`                                           | none (public GHCR image) |
| opencode   | `/srv/edge/stacks/opencode`               | `opencode` (hardened container)                     | `/home/opencode` bind mount (repos, toolchains, sessions, provider auth)        | `/etc/edge/opencode.env` |
| karakeep   | `/srv/edge/stacks/karakeep`               | `web`, `chrome`, `meilisearch`, `ollama`            | `/srv/karakeep/data`, `/srv/karakeep/meilisearch`, `/srv/karakeep/ollama`; local backups in `/var/backups/karakeep` | `/etc/edge/karakeep.env` |

Every app stack's compose manifest is versioned under `stacks/<app>/compose.yaml`
and live at `/srv/edge/stacks/<app>/compose.yaml`. Per-stack notes, environment
keys and volumes are in `stacks/<app>/README.md`; secret locations and rotation
notes are in [`docs/secrets.md`](secrets.md). Umami's maintenance units are
installed from the repository with `sudo stacks/umami/install-maintenance.sh`.

The host-side `compose.override.yaml` files for `unrom`, `namecada`, `veodee`,
`nohonu` and `hardvoxel` live in their app repositories alongside each app
compose file. The edge-owned manifests inline the hardening and network
overrides; the old `/srv/<app>` stack directories were removed during the
cutover (Authelia keeps user DB and data under `/srv/authelia`).

## Networks and isolation

Each app runs on its own Compose default network (`<app>_default`); only Caddy
is attached to all of them. Caddy keeps static address `172.20.0.250` on the
shared `edge` network, and the shared network carries only Caddy's static
address. The private-stack attachment uses `docker_web`, also joined only by
Caddy. Only Caddy publishes ports `80` and `443`; app stacks publish no host
ports. `opencode` runs on `opencode_default` and is reached only as
`opencode:4096` — see [`opencode.md`](opencode.md).

## App updates

`freshdock` was removed on 2026-11-23: the containers were deleted and each
stack's versioned compose override disables its profile. Updates now follow two
paths:

- **Stateless stacks** (`unrom`, `namecada`, `veodee`, `analytics`,
  `hardvoxel`): `systemd/edge-apps.timer` runs `bin/app-deploy.sh` every five
  minutes. It pulls the pinned images, recreates each stack health-gated, and
  alerts on failure. A failed apply retags the previous images, rolls the
  compose commit back, and freezes the stack until
  `~/.cache/edge-apps/frozen-<stack>` is removed. The manifests are edge-owned,
  so there is no per-stack git pull; `edge-deploy.timer` syncs them into
  `/srv/edge`.
- **Manual/stateful stacks**: `authelia`, `nohonu`, `umami`, `immich`,
  `karakeep`, `seafile`, `opencode`, `doku`, `beszel` and `kuma` are applied
  manually because upgrades may migrate data or need coordinated steps.

`edge-deploy.timer` runs `bin/deploy.sh` every five minutes, making a merge the
deploy for Caddy and host configuration. It pulls `/srv/edge`, validates, and
reloads or recreates Caddy only when its configuration changes. Image pins are
proposed by scheduled workflows, reviewed and merged:

- `pin-edge-images.yml` checks Caddy and GoAccess weekly.
- `pin-apps.yml` checks the app stack matrix every 30 minutes, validates a
  changed pin with `bin/validate.sh`, and opens a digest-pin PR.

## Repository layout

```text
Caddyfile                     global options + imports
caddy-policy.json             declarative routing/auth/upstream/redirect/log/TLS policy
Dockerfile                    caddy:2 pinned by digest, built with OVH DNS plugin
compose.yaml                  Caddy service (project name edge) + optional goaccess
sites/<app>.caddyfile         generated site blocks (do not edit directly)
snippets/*.caddyfile          shared snippets imported into sites
stacks/<app>/                 versioned compose, README and stack-specific maintenance
host/                         sshd, fail2ban, apt, journald and Docker host files
systemd/                      edge-deploy, edge-apps, edge-monitor, edge-alert, edge-cleanup
bin/                          deploy, validate, render, policy/model checks, health, cleanup
docs/                         deployment, security, secrets, opencode, architecture model
.github/workflows/            validate + scheduled image-pin PR workflows
```

`bin/validate.sh` checks the rendered Caddy policy, architecture model, Caddy
config, compiled policy, root compose and every stack compose file. `README.md`
documents host prerequisites, the deploy/rollback flow, monitoring, traffic
logs, cleanup and how to add an app or host.

## Host setup and changes

- Provision the host using the files under `host/` and the secret templates
  described in [`secrets.md`](secrets.md). Host hardening expectations are in
  [`security.md`](security.md).
- Create the shared `edge` network with subnet `172.20.0.0/16` before first
  start so the proxy's fixed address stays valid.
- Deploy Caddy with `bin/deploy.sh`; install the systemd units from `systemd/`
  as documented in `README.md`.
- Stateful stack changes are applied manually after a backup; stateless stack
  image updates flow through the reviewed pin PRs and `edge-apps.timer`.

Deferred or higher-friction work is tracked in [`TODO.md`](../TODO.md).
