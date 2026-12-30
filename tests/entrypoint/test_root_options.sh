#!/bin/sh
set -eu

mkdir -p /data
cat > /data/options.json <<'EOF'
{
  "token": "root-only-options-token",
  "public_url": "http://192.168.1.100:8765",
  "sync_extensions": false
}
EOF
chown root:root /data/options.json
chmod 0600 /data/options.json

/usr/local/bin/spotiflacd-entrypoint python /opt/spotiflacd/run.py &
pid=$!

cleanup() {
    kill "$pid" 2>/dev/null || true
    wait "$pid" 2>/dev/null || true
}
trap cleanup EXIT INT TERM

i=0
while [ "$i" -lt 30 ]; do
    if python -c "import urllib.request; urllib.request.urlopen('http://127.0.0.1:8765/healthz', timeout=2)" 2>/dev/null; then
        echo "Entrypoint read root-only options and started successfully."
        exit 0
    fi
    if ! kill -0 "$pid" 2>/dev/null; then
        echo "spotiflacd exited before becoming healthy." >&2
        exit 1
    fi
    i=$((i + 1))
    sleep 1
done

echo "spotiflacd did not become healthy in time." >&2
exit 1
