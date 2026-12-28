# Umami

This directory will hold the Umami deployment when it is moved into `edge`.

The live stack is still at `/srv/umami`, and its hand-installed copies are at:

- `/srv/umami/retention.sql`
- `/srv/umami/start-edge.sh`
- `/srv/umami/bootstrap-admin.mjs`
- `/etc/systemd/system/umami-retention.service`
- `/etc/systemd/system/umami-retention.timer`

## Admin bootstrap

The Umami image seeds `admin` with the known password `umami` in its
`01_init` Prisma migration. The compose file mounts `start-edge.sh` and
`bootstrap-admin.mjs` into the container: after migrations, the bootstrap
checks whether that default hash is still present and, if so, replaces it
with a bcrypt hash of `UMAMI_ADMIN_PASSWORD`. It fails startup if the password
is still default and `UMAMI_ADMIN_PASSWORD` is missing, shorter than 12
characters, or equal to `umami`. An already non-default password is left
unchanged.

Add `UMAMI_ADMIN_PASSWORD` to `/srv/umami/.env` before initializing a fresh
database; it is not needed once the admin password has been changed.

The public tracker host `stats.unrom.com` serves only the collector paths;
the authenticated admin UI is `umami.prmcn.dynv6.net` behind Authelia.

## Retention

The job runs hourly and deletes analytics rows older than 12 months. It also
enforces row-count caps on the event tables, deleting the oldest rows beyond
each cap: `website_event` 500k, `session` 200k, `session_data` 500k,
`event_data` 500k, `heatmap_event` 500k, `revenue` 100k, `session_replay` 20k.
It must run against the Umami PostgreSQL container.

When the stack is moved into `edge`, install the versioned units (the SQL file
is already in this repository and the unit reads it from `/srv/edge`):

```sh
sudo install -m 644 stacks/umami/systemd/umami-retention.service \
  /etc/systemd/system/umami-retention.service
sudo install -m 644 stacks/umami/systemd/umami-retention.timer \
  /etc/systemd/system/umami-retention.timer
sudo systemctl daemon-reload
sudo systemctl enable --now umami-retention.timer
```

The versioned unit targets the root `edge` project: `/srv/edge/stacks/umami`
and database container `edge-db-1`. The units installed on the live host still
use `/srv/umami` and `umami-db-1`, because the stack has not moved yet. Do not
install the versioned unit before the move.

The companion `umami-backup.timer` is still host-only and is not versioned here.
