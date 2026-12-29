# Umami

The live stack runs from `/srv/edge/stacks/umami` with secrets in
`/etc/edge/umami.env` (mode 600, owned by the deploy user) and the named volume
`umami_db-data`. Deploy/recreate manually because upgrades may migrate the
database:

```sh
cd /srv/edge/stacks/umami
sudo docker compose --env-file /etc/edge/umami.env up -d --wait
```

The retention SQL, maintenance scripts and host units live in this directory:

- `retention.sql`
- `backup.sh` (installed as `/usr/local/bin/umami-backup`)
- `start-edge.sh`
- `bootstrap-admin.mjs`
- `systemd/umami-retention.service`, `systemd/umami-retention.timer`
- `systemd/umami-backup.service`, `systemd/umami-backup.timer`
- `install-maintenance.sh`

## Admin bootstrap

The Umami image seeds `admin` with the known password `umami` in its
`01_init` Prisma migration. The compose file mounts `start-edge.sh` and
`bootstrap-admin.mjs` into the container: after migrations, the bootstrap
checks whether that default hash is still present and, if so, replaces it
with a bcrypt hash of `UMAMI_ADMIN_PASSWORD`. It fails startup if the password
is still default and `UMAMI_ADMIN_PASSWORD` is missing, shorter than 12
characters, or equal to `umami`. An already non-default password is left
unchanged.

Add `UMAMI_ADMIN_PASSWORD` to `/etc/edge/umami.env` before initializing a
fresh database; it is not needed once the admin password has been changed.

The public tracker host `stats.unrom.com` serves only the collector paths;
the authenticated admin UI is `umami.prmcn.dynv6.net` behind Authelia.

The unrom web app loads `/script.js` with a sha384 SRI tag; when a Umami image
bump changes that script, recompute `sha384sum` and update the `integrity`
attribute in unrom `web/app/root.tsx`.

## Retention

The job runs hourly and deletes analytics rows older than 12 months. It also
enforces row-count caps on the event tables, deleting the oldest rows beyond
each cap: `website_event` 500k, `session` 200k, `session_data` 500k,
`event_data` 500k, `heatmap_event` 500k, `revenue` 100k, `session_replay` 20k.
It must run against the Umami PostgreSQL container.

The retention unit targets `/srv/edge/stacks/umami/retention.sql` and database
container `umami-db-1`.

Install/update both maintenance jobs from this repository:

```sh
sudo stacks/umami/install-maintenance.sh
```

This installs `backup.sh` to `/usr/local/bin/umami-backup`, installs all four
unit files, reloads systemd, and enables the hourly retention timer plus the
daily 03:30 UTC backup timer.

## Backup

`umami-backup.timer` runs daily around 03:30 UTC and writes a custom-format
`pg_dump` to `/var/backups/umami/umami-<UTC>.dump` (mode 600, 14-day retention).
The dump stays on the host until the off-box backup work is set up.
