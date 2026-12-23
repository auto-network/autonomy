#!/usr/bin/env bash
# Install the estate's log retention on a box: no system log line is kept
# longer than 14 days (13 plus the day its file is open).
#
# Usage:
#   deploy-journal.sh <ssh-target>            install and apply
#   deploy-journal.sh <ssh-target> --erase    also delete every line written so far
#
# Installing it deletes every older line at once, --erase or not. Whoever still
# needs an old line (an open question about a login, a count of links) copies it
# first.
#
# journald alone is restarted; the services keep running and keep logging.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")"

TARGET="${1:?usage: deploy-journal.sh <ssh-target> [--erase]}"
ERASE=no
case "${2:-}" in
"") ;;
--erase) ERASE=yes ;;
*) echo "unknown arg: $2" >&2; exit 1 ;;
esac

REMOTE_TMP=$(ssh "$TARGET" "mktemp /tmp/autonomy-retention.XXXXXX")
cleanup() { ssh "$TARGET" "rm -f '$REMOTE_TMP'" >/dev/null 2>&1 || true; }
trap cleanup EXIT
scp -q journal/autonomy-retention.conf "$TARGET:$REMOTE_TMP"
ssh "$TARGET" REMOTE_TMP="$REMOTE_TMP" ERASE="$ERASE" bash -s <<'REMOTE'
set -euo pipefail
install -d /etc/systemd/journald.conf.d
install -m 0644 -o root -g root "$REMOTE_TMP" /etc/systemd/journald.conf.d/autonomy-retention.conf
systemctl restart systemd-journald
if [ "$ERASE" = yes ]; then
    journalctl --rotate
    journalctl --vacuum-time=1s
fi
journalctl --disk-usage
echo "oldest line kept:"
journalctl --no-pager --output=short-iso --quiet | head -n 1 | cut -d' ' -f1 || true
REMOTE
