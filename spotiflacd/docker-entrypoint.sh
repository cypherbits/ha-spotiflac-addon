#!/bin/sh
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
DATA_DIR="${SPOTIFLACD_DATA_DIR:-/data/mornye}"
TEMP_DIR="${SPOTIFLACD_TEMP_DIR:-/data/tmp}"

mkdir -p "$DATA_DIR" "$TEMP_DIR"

if [ "$(id -u)" = "0" ]; then
    chown -R "$PUID:$PGID" "$DATA_DIR" "$TEMP_DIR"
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi

exec "$@"
