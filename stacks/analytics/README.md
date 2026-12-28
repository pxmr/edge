# Analytics UI and API

Read-only analytics screen over Umami. The single container serves the Hono
API and the built Vite bundle from the pinned
`ghcr.io/pxmr/analytics:sha-cc4beb0@sha256:...` image.

## What it touches

| path                                    | mode | why                                      |
| --------------------------------------- | ---- | ---------------------------------------- |
| `/var/lib/analytics/view`               | `rw` | view DB written by the refresh job       |
| `/srv/edge/stacks/analytics/compose.yaml` | —  | stack definition                         |
| `/srv/edge/sites/analytics.caddyfile`   | —    | public route behind Authelia             |

The image runs read-only on its own default network; only the proxy joins it. It has
no database of its own: `analytics-refresh` replaces
`/var/lib/analytics/view/analytics.db` from Umami and restarts `analytics-app`.

## Start and update

`edge-apps.timer` runs `bin/app-deploy.sh` every five minutes. It pulls the
pinned image digest, recreates the stack health-gated, and rolls back and
freezes the stack on failure like the other stateless apps. Image updates are
digest bumps reviewed and merged in this repository; the manifest lives here
and is pulled by `edge-deploy.timer`; the stack entry skips the per-stack git
pull.

For the first install or an emergency update:

```sh
cd /srv/edge/stacks/analytics
docker compose -f compose.yaml -f compose.override.yaml pull
docker compose -f compose.yaml -f compose.override.yaml up -d --wait
```

## Refresh

The refresh script lives in the analytics source checkout at
`/srv/analytics/scripts/umami-refresh.sh`. Install the units once:

```sh
sudo install -m 644 /srv/edge/stacks/analytics/systemd/analytics-refresh.service \
  /etc/systemd/system/analytics-refresh.service
sudo install -m 644 /srv/edge/stacks/analytics/systemd/analytics-refresh.timer \
  /etc/systemd/system/analytics-refresh.timer
sudo systemctl daemon-reload
sudo systemctl enable --now analytics-refresh.timer
sudo systemctl start analytics-refresh.service
```

It exports `website_event` joined to `session` and `website` from
`umami-db-1`, imports the rows into a temp SQLite DB, atomically replaces the
view DB, and restarts `analytics-app`. It runs every 15 minutes.

The route is `analytics.prmcn.dynv6.net` behind Authelia. The API has no auth
of its own, so never publish its port; Caddy and the `edge` network are the
boundary.
