#!/bin/sh
# Umami Postgres -> view SQLite for the analytics UI.
#
# Keeps the screen's source contract: one row per pageview, joined to the
# session row for device/browser/OS/geo.

set -eu
umask 022

ROOT=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
VIEW_DIR=${VIEW_DIR:-/var/lib/analytics/view}
DB="$VIEW_DIR/analytics.db"
TMP="$VIEW_DIR/analytics.db.tmp"
CSV="$VIEW_DIR/views.csv"

mkdir -p "$VIEW_DIR"
trap 'rm -f "$TMP" "$CSV"' EXIT

docker exec umami-db-1 psql -U umami -d umami -v ON_ERROR_STOP=1 -c "
COPY (
  SELECT w.name AS service,
         e.created_at,
         e.url_path,
         e.url_query,
         e.page_title,
         e.referrer_domain,
         e.referrer_path,
         e.session_id,
         e.visit_id,
         s.device,
         s.browser,
         s.os,
         s.screen,
         s.language,
         s.country,
         s.region,
         s.city,
         s.distinct_id
  FROM website_event e
  JOIN session s
    ON s.session_id = e.session_id AND s.website_id = e.website_id
  JOIN website w ON w.website_id = e.website_id
  WHERE e.event_type = 1
  ORDER BY e.created_at
) TO STDOUT WITH CSV HEADER
" > "$CSV"

python3 "$ROOT/scripts/umami-import.py" --src "$CSV" --db "$TMP"
chmod 644 "$TMP"
mv "$TMP" "$DB"

# The API opens SQLite at startup; a file swap alone would keep the old inode.
if docker inspect -f '{{.State.Running}}' analytics-app >/dev/null 2>&1; then
  docker restart analytics-app >/dev/null
fi
