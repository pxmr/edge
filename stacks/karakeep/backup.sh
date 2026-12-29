#!/bin/sh
# Online backup of Karakeep: SQLite DB (WAL-safe backup API), assets, secrets
# and deployment manifests. The Meilisearch index is intentionally omitted; it
# is rebuildable from the database (Admin Settings > Background Jobs).
set -eu
umask 077

src=/srv/karakeep
edge=/srv/edge
env_file=/etc/edge/karakeep.env
dst=/var/backups/karakeep
keep_days=14
ts=$(date -u +%Y%m%dT%H%M%SZ)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

install -d -m 700 "$dst"

# Consistent SQLite copy while the app is running (WAL mode safe).
python3 - "$src/data/db.db" "$work/db.db" <<'PY'
import sqlite3
import sys

src = sqlite3.connect(f"file:{sys.argv[1]}?mode=ro", uri=True)
dst = sqlite3.connect(sys.argv[2])
with dst:
    src.backup(dst)
dst.close()
src.close()
PY

# Assets are content-addressed and not modified in place, so a live tar is fine.
if [ -d "$src/data/assets" ]; then
	tar -C "$src/data" -czf "$work/assets.tar.gz" assets
else
	tar -czf "$work/assets.tar.gz" --files-from /dev/null
fi

cp -p "$env_file" "$work/env"
cp -p "$edge/stacks/karakeep/compose.yaml" "$work/compose.yaml"
cp -p "$edge/sites/karakeep.caddyfile" "$work/karakeep.caddyfile"

tar -C "$work" -czf "$dst/karakeep-$ts.tar.gz.tmp" \
	db.db assets.tar.gz env compose.yaml karakeep.caddyfile
mv "$dst/karakeep-$ts.tar.gz.tmp" "$dst/karakeep-$ts.tar.gz"

find "$dst" -type f -name 'karakeep-*.tar.gz' -mtime +"$keep_days" -delete
