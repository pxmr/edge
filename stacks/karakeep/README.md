# Karakeep

Private bookmark library at <https://karakeep.prmcn.dynv6.net>, deployed from
this repository. It saves links, notes and files, crawls their content, and
uses a local Ollama instance for tagging, summaries and semantic search.

## Stack

| Service | Image | Purpose |
| ------- | ----- | ------- |
| `web` | `karakeep:0.36.0` (digest-pinned) | UI, API and workers; only service on `edge` |
| `chrome` | `karakeep-chrome:release` (digest-pinned) | Headless browser for crawling |
| `meilisearch` | `meilisearch:v1.55.0` (digest-pinned) | Full-text and vector index; rebuildable |
| `ollama` | `ollama:0.40.25` (digest-pinned) | Local inference, no API keys or data leaving the host |

State lives outside the checkout in `/srv/karakeep`:

```
/etc/edge/karakeep.env      secrets and inference settings (mode 600, debian-owned)
/srv/karakeep/data           db.db (SQLite, WAL) and assets/
/srv/karakeep/meilisearch    Meilisearch data
/srv/karakeep/ollama         model weights
```

The Caddy route is `sites/karakeep.caddyfile`; smoke and deep checks cover
`/` and `/api/health`. Karakeep owns authentication because its mobile apps and
browser extension call the API directly, so there is no Authelia gate.

## First start and upgrades

```sh
cd /srv/edge/stacks/karakeep
docker compose pull
docker compose up -d --wait
docker compose exec -T ollama ollama pull gemma3:4b
docker compose exec -T ollama ollama pull embeddinggemma
```

The model pull is a one-time step after a fresh data directory; weights remain
in `/srv/karakeep/ollama`. To upgrade Karakeep, change the image tag and digest
in `compose.yaml`, update the Ollama/Meilisearch versions only deliberately
(a newer Meilisearch cannot open an older data directory without its upgrade
flow), then `docker compose pull && docker compose up -d --wait`. The admin UI
has `Reindex All Bookmarks` and `Regenerate Embeddings` if the Meilisearch data
is ever discarded.

`DISABLE_SIGNUPS=true` is set after the first account is created. Add further
users from Admin Settings > Users List.

## Organizing convention

The account starts with four purpose tags (`use/act`, `use/read`,
`use/reference`, `use/make`) and five smart lists: **Inbox** (archived items
with none of those tags), **Act**, **Read**, **Reference** and **Make**.
Optionally add topic tags and the "why" note after saving; `use/*` is the only
manual classification. Do not let automatic tagging invent `use/*` tags.

## Backups

`karakeep-backup.timer` runs daily at 03:45 UTC into `/var/backups/karakeep`
(mode 700, 14-day retention). The archive contains a consistent SQLite copy via
the backup API, a tar of assets, `.env` and the deployment manifests. The
Meilisearch index is omitted; rebuild it from the admin UI after a restore.

```sh
sudo install -m 755 stacks/karakeep/backup.sh /usr/local/bin/karakeep-backup
sudo install -m 644 stacks/karakeep/systemd/karakeep-backup.service \
  stacks/karakeep/systemd/karakeep-backup.timer /etc/systemd/system/
sudo systemctl daemon-reload
sudo systemctl enable --now karakeep-backup.timer
sudo systemctl start karakeep-backup.service
```

This is an on-host backup; copy `/var/backups/karakeep` off the host as well.
To restore: stop the stack, restore `db.db` and `assets/` into
`/srv/karakeep/data`, start the stack, then run both index rebuild actions.
