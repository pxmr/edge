#!/bin/sh
# Dump the Umami PostgreSQL database in custom format.
# Installed as /usr/local/bin/umami-backup by install-maintenance.sh.
set -eu
umask 077

dir=/var/backups/umami
install -d -m 700 "$dir"

ts=$(date -u +%Y%m%dT%H%M%SZ)
tmp="$dir/.umami-$ts.dump.tmp"
docker exec umami-db-1 pg_dump -U umami -Fc umami > "$tmp"
mv "$tmp" "$dir/umami-$ts.dump"
find "$dir" -type f -name 'umami-*.dump' -mtime +14 -delete
