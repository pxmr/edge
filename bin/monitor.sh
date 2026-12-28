#!/bin/sh
# Scheduled monitor: smoke, deep upstream health and certificate expiry, with
# two ways to reach a human. Runs from edge-monitor.timer every five minutes.
#
# Config lives in /etc/edge/monitor.env (mode 600, owned by the service user);
# see monitor.env.example. Nothing here needs root; the live Caddy drift check
# uses the local Docker socket (debian is in the docker group).
#
# The on-host timer cannot notice a dead host or a broken network. Point
# MONITOR_PING_URL at a Healthchecks.io check and it alerts when pings stop.
set -eu

TARGET="${SMOKE_TARGET:-127.0.0.1}"

# shellcheck source=/dev/null
[ -f /etc/edge/monitor.env ] && . /etc/edge/monitor.env

CERT_DAYS="${MONITOR_CERT_DAYS:-14}"
DISK_PERCENT="${MONITOR_DISK_PERCENT:-85}"
report=""
fail=0

collect() {
	label=$1
	shift
	if ! out=$("$@" 2>&1); then
		fail=1
		report="${report}${report:+
}$label:
$out"
	fi
}

# Check the two ACME paths in use: plain HTTP-01 on the apex hosts. A renewal
# failure is shared by every certificate in the same store, so one of each is
# enough to catch the common failure.
cert_check() {
	host=$1
	if ! echo | timeout 10 openssl s_client -connect "$TARGET:443" \
		-servername "$host" 2>/dev/null \
		| openssl x509 -noout -checkend "$((CERT_DAYS * 86400))" >/dev/null 2>&1; then
		fail=1
		report="${report}${report:+
}certificate $host: missing, invalid, or expires within ${CERT_DAYS}d"
	fi
}

# Warn when any local filesystem reaches the configured usage percentage.
# Excludes pseudo-filesystems and the Docker overlay mounts.
disk_check() {
	if ! out=$(df -P -l -x tmpfs -x devtmpfs -x squashfs -x overlay | awk -v limit="$DISK_PERCENT" '
		NR > 1 {
			pct = $5
			sub(/%$/, "", pct)
			if (pct + 0 >= limit) {
				printf "%s (%s) is %s full, %s available\n", $6, $1, $5, $4
			}
		}
	'); then
		fail=1
		report="${report}${report:+
}disk usage: df failed"
		return
	fi
	if [ -n "$out" ]; then
		fail=1
		report="${report}${report:+
}disk usage at or above ${DISK_PERCENT}%:
$out"
	fi
}

edge_network_check() {
	caddy="${EDGE_CADDY_CONTAINER:-edge-caddy-1}"
	if ! members=$(docker network inspect edge \
		--format '{{range .Containers}}{{println .Name}}{{end}}' 2>&1); then
		fail=1
		report="${report}${report:+
}edge network inspect failed:
$members"
		return
	fi
	unexpected=$(printf '%s\n' "$members" | sed '/^$/d' | grep -vx "$caddy" || true)
	if [ -n "$unexpected" ]; then
		fail=1
		report="${report}${report:+
}unexpected containers on shared edge network:
$unexpected"
	fi
}

collect "smoke" ./bin/smoke.sh
collect "health" ./bin/health.sh
collect "policy drift" python3 ./bin/caddy_drift_check.py
edge_network_check
cert_check nohonu.com
cert_check unrom.com
disk_check

if [ "$fail" -eq 0 ]; then
	echo "edge monitor: ok"
	if [ -n "${MONITOR_PING_URL:-}" ]; then
		curl -fsS -m 10 -o /dev/null "$MONITOR_PING_URL" || true
	fi
	exit 0
fi

echo "edge monitor: FAIL"
printf '%s\n' "$report"

msg="edge monitor: FAIL on $(hostname) at $(date -u +%Y-%m-%dT%H:%M:%SZ)
$report"

if [ -n "${ALERT_WEBHOOK_URL:-}" ]; then
	if ! curl -fsS -m 10 -H "Title: edge monitor" -d "$msg" \
		"$ALERT_WEBHOOK_URL" >/dev/null; then
		echo "monitor: failed to deliver the alert" >&2
	fi
else
	echo "monitor: no ALERT_WEBHOOK_URL configured in /etc/edge/monitor.env" >&2
fi

if [ -n "${MONITOR_PING_URL:-}" ]; then
	curl -fsS -m 10 -o /dev/null "${MONITOR_PING_URL}/fail" || true
fi

exit 1
