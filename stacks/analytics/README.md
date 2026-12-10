# Analytics collector

Read-only server analytics: the collector turns Caddy's access logs into a
SQLite projection that the analytics UI reads. Code and contract live in the
`analytics` repository; this directory is only the deployment.

Status: **collector and UI/API installed.** The app image is built on the host
from `/srv/analytics`; its GHCR package exists but is private, so the host does
not pull it. The collector remains `ghcr.io/pxmr/analytics-collector:latest`.

## What it touches

| path                            | mode | why                                                        |
| ------------------------------- | ---- | ---------------------------------------------------------- |
| `edge_access-logs` volume       | `ro` | Caddy's per-site logs; the container reads `/logs`          |
| `/var/lib/analytics`            | `rw` | raw archive, `analytics.db`, `visitor.key`, `geoip/`        |
| `ghcr.io/pxmr/analytics-collector` | — | one static binary, ~11 MB                                |

It has **no network** (`--network none`), a read-only root filesystem, all
capabilities dropped and `no-new-privileges`. It runs as root *inside* the
container because Caddy writes the volume root-owned, mode 600 — the same reason
the GoAccess container works. The sandbox, not the uid, is the boundary.

## Why a unit and not a compose service

All three stages are one-shot jobs (`archive`, `ingest`, `prune`) with no
listeners and no long-running process. `umami-retention` is deployed the same
way. A compose service would add a lifecycle with nothing to supervise.

## Install

Requires the image to exist and the host to be able to pull it. For a private
package, log in once as the user the unit runs as:

```sh
sudo -u debian docker login ghcr.io
```

Then:

```sh
sudo install -d -m 755 /var/lib/analytics

sudo install -m 644 stacks/analytics/systemd/analytics-collector.service \
  /etc/systemd/system/analytics-collector.service
sudo install -m 644 stacks/analytics/systemd/analytics-collector.timer \
  /etc/systemd/system/analytics-collector.timer

sudo systemctl daemon-reload
sudo systemctl enable --now analytics-collector.timer

# first run, foreground, to watch it work
sudo systemctl start analytics-collector.service
journalctl -u analytics-collector -n 50
```

Failures alert through `edge-alert@.service`, which needs
`/etc/edge/monitor.env` (see the root README).

## UI and API

The screen is one container: Hono serves `/api/*` and the built Vite bundle.
It reads the **Umami-derived `view` DB**, not the collector's `event` table.

```
/srv/analytics                    git checkout + Dockerfile
/var/lib/analytics/view/          view DB written by the refresh job
/var/lib/analytics/view/analytics.db
/srv/edge/stacks/analytics/compose.yaml
/srv/edge/sites/analytics.caddyfile
```

Create the view directory, build the local image and start the stack:

```sh
sudo install -d -o debian -g debian -m 755 /var/lib/analytics/view

cd /srv/analytics
docker build -t analytics-app:latest .

cd /srv/edge/stacks/analytics
docker compose up -d --wait
```

The GHCR workflow publishes `ghcr.io/pxmr/analytics`, but that package is
private. Either make it public (the collector package already is) or add a
GHCR login for `debian`; then switch the compose image to the GHCR name. Until
then the host builds locally, which is deterministic enough for this stack.

The first refresh creates the DB:

```sh
sudo install -m 644 /srv/edge/stacks/analytics/systemd/analytics-refresh.service \
  /etc/systemd/system/analytics-refresh.service
sudo install -m 644 /srv/edge/stacks/analytics/systemd/analytics-refresh.timer \
  /etc/systemd/system/analytics-refresh.timer
sudo systemctl daemon-reload
sudo systemctl enable --now analytics-refresh.timer
sudo systemctl start analytics-refresh.service
```

`analytics-refresh.service` exports `website_event` joined to `session` and
`website` from `umami-db-1`, imports it into a temp DB, atomically replaces
`analytics.db`, and restarts `analytics-app`. The API opens SQLite at startup,
so the restart is required. It runs every 15 minutes.

The route is `analytics.metal.petermichon.fr` behind the same basic auth as
`logs.unrom.com`. `analytics.unrom.com` needs a DNS A record before it can be
added. The API has no auth of its own, so never publish its port; Caddy and the
`edge` network are the boundary.

## GeoIP

Country and ASN come from MMDB files under `/var/lib/analytics/geoip/`:

```
/var/lib/analytics/geoip/dbip-city-lite.mmdb
/var/lib/analytics/geoip/dbip-asn-lite.mmdb
```

DB-IP Lite is free and needs no account (CC BY 4.0). Download the current
month's files and place them under those names:

```sh
cd /var/lib/analytics/geoip
curl -sSL https://download.db-ip.com/free/dbip-city-lite-$(date +%Y-%m).mmdb.gz | sudo gunzip -c | sudo tee dbip-city-lite.mmdb >/dev/null
curl -sSL https://download.db-ip.com/free/dbip-asn-lite-$(date +%Y-%m).mmdb.gz  | sudo gunzip -c | sudo tee dbip-asn-lite.mmdb  >/dev/null
```

The data refreshes monthly. After replacing the files, backfill:

```sh
sudo systemctl start analytics-collector.service   # normal run
# or, to re-derive existing rows with the new database:
sudo -u debian docker run --rm -v edge_access-logs:/logs:ro -v /var/lib/analytics:/data \
  ghcr.io/pxmr/analytics-collector:latest ingest --src /data/raw --live /logs \
  --db /data/analytics.db --key /data/visitor.key \
  --geoip /data/geoip/dbip-city-lite.mmdb --asn /data/geoip/dbip-asn-lite.mmdb --fresh
```

## First run and backfill

Docker creates `/var/lib/analytics` as root if it is missing. On the first run
the archive is empty, so `ingest` reads the live files plus whatever Caddy has
already rotated; Caddy keeps 30 days, so that is the backfill ceiling.

`/var/lib/analytics/visitor.key` is generated on the first ingest. **Back it
up.** It is the only thing that cannot be re-derived: losing it means future
visitor ids no longer line up with past ones. A rebuild with the same key is
deterministic.

## Verify

```sh
docker run --rm -v edge_access-logs:/logs:ro -v /var/lib/analytics:/data \
  ghcr.io/pxmr/analytics-collector:latest prune --src /data/raw \
  --db /data/analytics.db --keep-raw-days 90 --dry-run
```

```sh
sqlite3 /var/lib/analytics/analytics.db \
  'select service, count(*) from event group by 1 order by 2 desc;'
```

## Later

The API and the UI are separate images and separate units. When the UI is ready
it takes `logs.unrom.com` from the GoAccess report; during development it can
live at `analytics.unrom.com` behind the same basic auth as `logs.unrom.com`.
