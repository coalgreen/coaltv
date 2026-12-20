#!/bin/sh
# Make sure the data folder belongs to the app user, then drop root privileges.
set -e
PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
mkdir -p "${DATA_DIR:-/data}"
if [ "$(id -u)" = "0" ]; then
  chown -R "$PUID:$PGID" "${DATA_DIR:-/data}" 2>/dev/null || true
  if command -v setpriv >/dev/null 2>&1; then
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
  fi
fi
exec "$@"
