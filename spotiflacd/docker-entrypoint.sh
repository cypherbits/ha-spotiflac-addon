#!/bin/sh
set -eu

PUID="${PUID:-1000}"
PGID="${PGID:-1000}"
DATA_DIR="${SPOTIFLACD_DATA_DIR:-/data/mornye}"
TEMP_DIR="${SPOTIFLACD_TEMP_DIR:-/data/tmp}"
CACHE_DIR="${SPOTIFLACD_CACHE_DIR:-/data/cache}"
ARCHIVE_DIR="${SPOTIFLACD_ARCHIVE_DIR:-/data/archive}"
ARCHIVE_INDEX="${SPOTIFLACD_ARCHIVE_INDEX:-/data/state/archive.sqlite3}"
ARCHIVE_STATE_DIR="$(dirname "$ARCHIVE_INDEX")"

mkdir -p "$DATA_DIR" "$TEMP_DIR" "$CACHE_DIR" "$ARCHIVE_DIR" "$ARCHIVE_STATE_DIR"

# Home Assistant writes /data/options.json as root with restricted permissions.
# Read it while privileged, then hand a private copy to the unprivileged process.
OPTIONS_SOURCE="${SPOTIFLACD_OPTIONS_FILE:-/data/options.json}"
if [ -r "$OPTIONS_SOURCE" ]; then
    OPTIONS_COPY="/tmp/spotiflacd-options.json"
    cp "$OPTIONS_SOURCE" "$OPTIONS_COPY"
    chown "$PUID:$PGID" "$OPTIONS_COPY"
    chmod 0600 "$OPTIONS_COPY"
    export SPOTIFLACD_OPTIONS_FILE="$OPTIONS_COPY"
fi

chown_if_needed() {
    current="$(stat -c '%u:%g' "$1" 2>/dev/null || true)"
    if [ "$current" != "$PUID:$PGID" ]; then
        chown -R "$PUID:$PGID" "$1"
    fi
}

if [ "$(id -u)" = "0" ]; then
    chown_if_needed "$DATA_DIR"
    chown_if_needed "$TEMP_DIR"
    chown_if_needed "$CACHE_DIR"
    chown_if_needed "$ARCHIVE_DIR"
    chown_if_needed "$ARCHIVE_STATE_DIR"
    exec setpriv --reuid="$PUID" --regid="$PGID" --clear-groups "$@"
fi

exec "$@"
