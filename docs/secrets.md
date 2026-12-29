# Host secrets

All persistent service secrets live under `/etc/edge` (directory mode `750`,
owned by the deploy user), with each env file mode `600`. Never commit real
values; stack `.env.example` files are templates only.

| File | Used by | Contents / rotation notes |
| --- | --- | --- |
| `/etc/edge/edge.env` | Caddy | OVH API credentials for the `*.nohonu.com` wildcard cert. Rotate the OVH consumer key in the OVH manager, update the file, and recreate Caddy. |
| `/etc/edge/authelia.env` | Authelia | Session, storage-encryption and identity-validation reset secrets. Rotating session/reset secrets logs users out; do not change the storage-encryption key without migrating the encrypted SQLite data. Recreate the stack after edits. |
| `/etc/edge/beszel-agent.env` | Beszel agent | Agent `KEY` created by the Beszel hub. Reissue from the hub and recreate the agent if rotated. |
| `/etc/edge/umami.env` | Umami | `POSTGRES_PASSWORD` and `APP_SECRET`. Update the Postgres role password in the same step as the env file; changing `APP_SECRET` invalidates sessions. Recreate the stack. |
| `/etc/edge/opencode.env` | OpenCode container | `OPENCODE_PASSWORD` for Basic auth. Rotate with `openssl rand -hex 24` and recreate the container; paired clients must reconnect. |
| `/etc/edge/monitor.env` | `edge-monitor` | Alert webhook / push monitor URL and thresholds. No stack recreate needed; restart the timer/unit if changed. |
| `/etc/edge/immich.env` | Immich stack | DB credentials plus paths/version (`UPLOAD_LOCATION`, `DB_DATA_LOCATION`, `TZ`, `IMMICH_VERSION`). If rotating `DB_PASSWORD`, run `ALTER USER` in `immich_postgres` with the same value, then recreate the stack. See `stacks/immich/.env.example`. |
| `/etc/edge/karakeep.env` | Karakeep stack + backup | Auth/Meilisearch secrets and Ollama/model settings. Changing `MEILI_MASTER_KEY` requires recreating both web and meilisearch with the same value; changing `NEXTAUTH_SECRET` invalidates sessions. The backup archive includes this file. See `stacks/karakeep/.env.example`. |
| `/etc/edge/seafile.env` | Seafile/Seadoc stack | DB/Redis/JWT/init-admin and feature settings. `INIT_SEAFILE_*` variables only bootstrap a fresh database; change the admin password in the UI. Rotating `JWT_PRIVATE_KEY` invalidates sessions; DB/Redis password changes must be applied to MariaDB/Redis too. Recreate the stack after edits. See `stacks/seafile/.env.example`. |

`nohonu` and `veodee` have no `/etc/edge/*.env` files and no host secrets.
`nohonu` uses inline compose config (`PORT`, `SITES_DIR`, `DATABASE_URL`,
`SUBDOMAIN_BASE`, optional `COMMIT_SHA`) and persists state in the
`nohonu_nohonu_data` volume. `veodee` is a static PWA with no environment keys
or persistent server volumes.

## Operational notes

- Validate a stack before recreating it:
  - Immich/Karakeep read their env files directly via Compose.
  - Seafile is run manually with
    `sudo docker compose --env-file /etc/edge/seafile.env -f /srv/edge/stacks/seafile/compose.yaml ...`.
- Karakeep backup (`/usr/local/bin/karakeep-backup`, source in
  `stacks/karakeep/backup.sh`) archives `/etc/edge/karakeep.env` as `env`
  alongside the SQLite copy and assets.
- Stale copies must not be recreated: Immich used `/srv/immich/.env`, Karakeep
  `/srv/karakeep/.env`, and Seafile `/opt/seafile/.env`; those paths are
  removed after migration to `/etc/edge`.
- Older `/home/debian/docker/immich/.env` and `/opt/seafile` compose files are
  legacy and unused by the edge stacks.
