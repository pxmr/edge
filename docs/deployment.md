# Deployment source of truth

Status: **target design, not current deployment.**

This repository currently owns the shared Caddy proxy and its access/report
tooling. The application stacks are still deployed from separate directories on
the host. The goal is for `edge` to own the deployment manifests for the whole
host so a new server can be brought up from this repository plus secrets.

Application source code stays in the application repositories. `edge` owns only
the deployment layer:

- public hostnames and Caddy configuration
- TLS and the shared `edge` network
- image tags/digests
- service definitions, ports, volumes and restart policy
- deployment, rollback, backup and retention jobs
- monitoring and alerting
- secret templates (never real secret values)

## Current inventory

| Stack     | Current location      | Services                       | Persistent data                                                                 | Secrets                                      |
| --------- | --------------------- | ------------------------------ | ------------------------------------------------------------------------------- | -------------------------------------------- |
| Caddy     | `/srv/edge`           | `caddy`, `goaccess`            | `edge_caddy-data`, `edge_caddy-config`, `edge_access-logs`, `edge_stats-report` | `/etc/edge/edge.env`, `/etc/edge/stats-auth` |
| Umami     | `/srv/umami` (compose versioned in `stacks/umami/`) | `umami`, `db`                  | `umami_db-data`                                                                 | `/srv/umami/.env`                            |
| unrom     | `/srv/unrom`          | `unrom-api`, `unrom-web`       | none                                                                            | none                                         |
| nohonu    | `/srv/nohonu`         | `nohonu-backend`, `nohonu-web` | `nohonu_nohonu_data`                                                            | not yet inventoried                          |
| veodee    | `/srv/veodee`         | `veodee`                       | none                                                                            | not yet inventoried                          |
| namecada  | `/srv/namecada`       | `namecada`                     | none                                                                            | none                                         |
| hardvoxel | `/srv/hardvoxel`      | `hardvoxel-web`                | none                                                                            | none                                         |
| platformer| `/home/debian/git/platformer` | `platformer-web`       | none                                                                            | none                                         |
| netdata   | `/srv/edge/stacks/netdata` (compose versioned in `stacks/netdata/`) | `netdata` | `netdata_config`, `netdata_lib`, `netdata_cache` | none |
| doku      | `/srv/edge/stacks/doku` (compose versioned in `stacks/doku/`) | `doku` | none (scan cache in tmpfs) | none |
| beszel    | `/srv/edge/stacks/beszel` (compose versioned in `stacks/beszel/`) | `beszel`, `beszel-agent` | `beszel_data`, `beszel_agent_data`, `beszel_socket` | `/etc/edge/beszel-agent.env` (`KEY` for the agent, deploy-user owned) |
| uptime-kuma | `/srv/edge/stacks/kuma` (compose versioned in `stacks/kuma/`) | `uptime-kuma` | `kuma_data` | none |
| seafile   | `/srv/edge/stacks/seafile` (compose versioned in `stacks/seafile/`) | `seafile`, `seadoc`, `db` (`seafile-mysql`), `redis` (`seafile-redis`) | `/opt/seafile-data`, `/opt/seadoc-data`, `/opt/seafile-mysql/db` | `/opt/seafile/.env` |
| immich    | `/srv/edge/stacks/immich` (compose versioned in `stacks/immich/`) | `immich-server`, `immich-machine-learning`, `redis`, `database` (`immich_postgres`) | `/srv/immich/library`, `/srv/immich/postgres`, `/srv/immich/model-cache` | `/srv/immich/.env` |
| analytics | `/srv/edge/stacks/analytics` (compose versioned), `/srv/analytics` (refresh scripts), collector image `ghcr.io/pxmr/analytics-collector` | `analytics-app` UI/API, `analytics-collector` timer | `/var/lib/analytics` (collector DB/raw/key, `view/analytics.db`) | GHCR pull credentials if the packages are private |
| opencode  | host process (systemd, documented in `docs/opencode.md`) | `opencode serve` | `~/.local/share/opencode` (sessions, provider auth) | `/etc/opencode/server.env` |
| karakeep  | `/srv/edge/stacks/karakeep` (compose versioned in `stacks/karakeep/`) | `web`, `chrome`, `meilisearch`, `ollama` | `/srv/karakeep/data`, `/srv/karakeep/meilisearch`, `/srv/karakeep/ollama`; local backups in `/var/backups/karakeep` | `/srv/karakeep/.env` |

`hardvoxel` builds its site image from source, so it is deployed manually until
it publishes an image and can join `bin/app-deploy.sh`.

`/etc/systemd/system` also holds `umami-retention.timer` and an unversioned
`umami-backup.timer`; neither is installed from this repository yet. The
analytics collector's units are versioned under `stacks/analytics/` and are
likewise not installed until its image is published.

Two live deltas are easy to miss. `/srv/unrom/deploy/compose.override.yaml` is
untracked and carries the `edge` aliases plus the bundled-Caddy disable, so the
unrom repository alone cannot reproduce the live route. And `platformer` runs
from `/home/debian/git/platformer`, not `/srv`.

### App updates

`freshdock` was removed on 2026-11-23: the containers were deleted and each
stack's untracked `compose.override.yaml` disables its profile, so a
`--profile deploy` cannot bring it back. Four per-stack instances had been
racing host-wide, and an interrupted recreate left `nohonu-backend` created but
never started for six days.

Updates now come from `systemd/edge-apps.timer`, which runs
`bin/app-deploy.sh` every five minutes for the stateless stacks (`unrom`,
`namecada`, `veodee`). It pulls the repo and images, recreates health-gated,
and alerts. A failed apply retags the previous images, rolls the compose commit
back, and freezes the stack until `~/.cache/edge-apps/frozen-<stack>` is
removed, so a bad `:latest` does not retry every five minutes. It is a normal
host script using the docker CLI; no container holds the Docker socket.
`nohonu` and `umami` stay manual because their upgrades can migrate data.
`analytics` is deployed from this repository's `stacks/analytics/compose.yaml`
by `edge-deploy.timer`: a compose change (including a Renovate digest bump)
pulls and recreates the stack health-gated, with the same commit rollback if
apply fails.

All application services join the external `edge` network. Only Caddy publishes
ports `80` and `443`; the `127.0.0.1:3000`/`:3001` binds on unrom are debugging
fallbacks, not required by the proxy. `opencode` is the exception: it runs on
the host and the proxy reaches it on the bridge gateway, scoped by ufw — see
[`opencode.md`](opencode.md).

Umami's compose file (with pinned image digests) and retention job are versioned
here under `stacks/umami/`, but the running host still uses copies in
`/srv/umami` and `/etc/systemd/system`. Renovate can see and bump the digests
here; applying a bump is a manual compose recreate because upgrades may migrate
the database.

## Target layout

```text
edge/
  compose.yaml
  stacks/
    caddy/compose.yaml
    umami/compose.yaml
    unrom/compose.yaml
    nohonu/compose.yaml
    veodee/compose.yaml
    namecada/compose.yaml
    platformer/compose.yaml
  docs/deployment.md
  docs/security.md
  host/sshd/
  host/fail2ban/
  bin/bootstrap.sh
  bin/deploy.sh
  bin/app-deploy.sh
  bin/alert.sh
  bin/health.sh
  bin/monitor.sh
  bin/backup.sh
  monitor.env.example
  renovate.json
  systemd/edge-monitor.service
  systemd/edge-monitor.timer
  systemd/edge-deploy.service
  systemd/edge-deploy.timer
  systemd/edge-apps.service
  systemd/edge-apps.timer
  systemd/edge-alert@.service
  .env.example
```

Root compose:

```yaml
name: edge
include:
  - stacks/caddy/compose.yaml
  - stacks/umami/compose.yaml
  - stacks/unrom/compose.yaml
  - stacks/nohonu/compose.yaml
  - stacks/veodee/compose.yaml
```

`bootstrap.sh` should:

1. check Docker/Compose
2. create the external `edge` network
3. create `/etc/edge` and install `.env.example` files
4. install the Umami retention timer
5. validate the compose files

`deploy.sh` should:

1. refuse to run on a dirty work tree
2. `git pull --ff-only`
3. validate (`bin/validate.sh`, which runs `docker compose config`)
4. pull or build changed images
5. `docker compose up -d --wait`
6. run the existing smoke test (report only)
7. run `bin/health.sh` (report only, never a rollback gate)
8. roll back to the previous commit on validation or apply failure

The smoke and health results are warnings because they describe the apps: a
rollback cannot fix an upstream outage, and a config that fails to load never
replaces the running one. `systemd/edge-monitor.timer` runs the same checks on
a schedule so a broken app is noticed without a deploy. `systemd/edge-deploy.timer`
runs the deploy script itself every five minutes, making a merge the deploy;
Renovate supplies the digest bumps as PRs. `systemd/edge-apps.timer` runs
`bin/app-deploy.sh` for the stateless app stacks (pull, recreate health-gated,
roll back a failed compose change, alert); stateful stacks stay manual.

## Deferred, higher-friction work

Tracked in [`TODO.md`](../TODO.md). Do these only with a backup and a tested
restore path.

## Cutover risks

- A changed Compose project name changes anonymous/default volume names.
- App secrets are not all known yet.
- Some app stacks use their own default networks as well as `edge`; removing
  those networks can break inter-service DNS.
- Caddy service names and aliases are part of the proxy contract.
- Image tags such as `latest` are not reproducible; moving to digests changes
  the update workflow.
