#!/bin/sh
# Weekly host cleanup, run by edge-cleanup.timer as root.
#
# Bounds the caches that otherwise grow with every deploy/update:
#   - Docker build cache and unused images older than seven days
#   - APT package archives and orphaned packages (including old kernels)
#   - systemd journal (also capped by journald.conf.d)
#
# Deliberately never prunes volumes, containers or images still referenced by
# a container. Unused old image tags/digests are removed after seven days.
set -eu

DOCKER_CACHE_AGE="${CLEANUP_DOCKER_CACHE_AGE:-168h}"

echo "==> docker build cache older than $DOCKER_CACHE_AGE"
docker builder prune -af --filter "until=$DOCKER_CACHE_AGE"

echo "==> unused docker images older than $DOCKER_CACHE_AGE"
docker image prune -af --filter "until=$DOCKER_CACHE_AGE"

echo "==> apt autoremove + clean"
DEBIAN_FRONTEND=noninteractive apt-get -y autoremove --purge
apt-get clean

echo "==> journal vacuum"
journalctl --vacuum-size=200M

echo "cleanup complete"
