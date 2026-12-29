#!/bin/sh
# Install the versioned Umami backup and retention host jobs.
#
# Run from a checkout with root privileges (or via sudo):
#   sudo stacks/umami/install-maintenance.sh
set -eu

if [ "$(id -u)" -ne 0 ]; then
	echo "install-maintenance.sh must run as root (use sudo)" >&2
	exit 1
fi

here=$(CDPATH= cd -- "$(dirname -- "$0")" && pwd)

install -m 755 "$here/backup.sh" /usr/local/bin/umami-backup
install -m 644 "$here/systemd/umami-retention.service" /etc/systemd/system/umami-retention.service
install -m 644 "$here/systemd/umami-retention.timer" /etc/systemd/system/umami-retention.timer
install -m 644 "$here/systemd/umami-backup.service" /etc/systemd/system/umami-backup.service
install -m 644 "$here/systemd/umami-backup.timer" /etc/systemd/system/umami-backup.timer

systemctl daemon-reload
systemctl enable --now umami-retention.timer umami-backup.timer
echo "installed and enabled Umami backup + retention timers"
