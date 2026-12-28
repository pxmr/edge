#!/bin/sh
# Validate the Caddyfile and the compose file. Used locally and by deploy.
set -eu
cd "$(dirname "$0")/.."

IMAGE="${IMAGE:-edge-caddy}"
AUTH="${STATS_AUTH_FILE:-/etc/edge/stats-auth}"
# Caddy substitutes env placeholders while adapting the Caddyfile. Production
# gets the real key from /etc/edge/edge.env; validation only needs a non-empty
# placeholder so the header-gate matcher compiles.
GATE_KEY="${OPENCODE_GATE_KEY:-validation-placeholder}"

# Caddy resolves {file.*} while loading the config and refuses to start without
# the report's basic-auth hash, so a missing file is a validation error rather
# than a reason to skip the mount. CI passes STATS_AUTH_FILE with a throwaway
# hash so validation does not need the real secret.
if [ ! -s "$AUTH" ]; then
	echo "$AUTH is missing or empty;" >&2
	echo "install the report password hash first (see README)" >&2
	exit 1
fi

# caddy-policy.json is the source of truth for site routing/auth config;
# fail if sites/*.caddyfile was hand-edited or has not been regenerated.
python3 bin/caddy_render.py --check

# Finite-state structural model: compose network/auth reachability, fail2ban
# ban invariants, and deploy rollback state machine.
python3 bin/architecture_model.py

# The config uses the OVH DNS provider, so validation needs the built image.
if ! docker image inspect "$IMAGE" >/dev/null 2>&1; then
	echo "building $IMAGE for validation" >&2
	docker build -t "$IMAGE" .
fi

# Mount only what the config reads, so validation never sees .git or .env.
docker run --rm \
	-e "OPENCODE_GATE_KEY=$GATE_KEY" \
	-v "$AUTH":/etc/edge/stats-auth:ro \
	-v "$PWD/Caddyfile":/etc/caddy/Caddyfile:ro \
	-v "$PWD/sites":/etc/caddy/sites:ro \
	-v "$PWD/snippets":/etc/caddy/snippets:ro \
	"$IMAGE" \
	caddy validate --config /etc/caddy/Caddyfile --adapter caddyfile

# Check the compiled routing/auth policy against caddy-policy.json. This catches
# unclassified hosts, unexpected auth modes/upstreams, unsafe redirects, missing
# fail2ban log sinks, and missing TLS automation before deploy/CI passes.
COMPILED="$(mktemp)"
trap 'rm -f "$COMPILED"' EXIT
docker run --rm \
	-e "OPENCODE_GATE_KEY=$GATE_KEY" \
	-v "$AUTH":/etc/edge/stats-auth:ro \
	-v "$PWD/Caddyfile":/etc/caddy/Caddyfile:ro \
	-v "$PWD/sites":/etc/caddy/sites:ro \
	-v "$PWD/snippets":/etc/caddy/snippets:ro \
	"$IMAGE" \
	caddy adapt --config /etc/caddy/Caddyfile --adapter caddyfile > "$COMPILED"
python3 bin/caddy_policy.py --compiled "$COMPILED" --policy caddy-policy.json

docker compose config -q
docker compose -f stacks/unrom/compose.yaml config -q
docker compose -f stacks/namecada/compose.yaml config -q
docker compose -f stacks/veodee/compose.yaml config -q
docker compose -f stacks/nohonu/compose.yaml config -q
docker compose -f stacks/hardvoxel/compose.yaml config -q
docker compose \
	-f stacks/analytics/compose.yaml \
	-f stacks/analytics/compose.override.yaml \
	config -q
