#!/bin/sh
# Same startup as the image's scripts/start-docker.sh, with the admin
# bootstrap inserted after migrations and before the server accepts traffic.
set -e
export PATH="$PWD/node_modules/.bin:$PATH"

node scripts/check-db.js
node scripts/bootstrap-admin.mjs
node scripts/update-tracker.js

# See scripts/start-docker.sh in the image: force all interfaces so the
# healthcheck can reach the server regardless of the container hostname.
export HOSTNAME=0.0.0.0
exec node server.js
