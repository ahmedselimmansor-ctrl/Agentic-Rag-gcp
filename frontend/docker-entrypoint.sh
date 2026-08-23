#!/bin/sh
# Render the nginx config from the environment.
#
# Runs from /docker-entrypoint.d/ before nginx starts, so it must NOT exec
# nginx itself — the base image's entrypoint does that after all these scripts
# have run.
set -eu

BACKEND_URL="${BACKEND_URL:-http://backend:8000}"
PORT="${PORT:-8080}"

# Cloud Run routes to a service by the Host header. Passing the browser's Host
# through (`proxy_set_header Host $host`) makes Cloud Run's front end look up a
# service that does not exist and return 404. The upstream's own hostname is
# what must be sent, so derive it from BACKEND_URL.
BACKEND_HOST="$(printf '%s' "$BACKEND_URL" | sed -e 's|^[a-z]*://||' -e 's|/.*$||')"

case "$BACKEND_URL" in
    https://*) BACKEND_SSL="on" ;;
    *)         BACKEND_SSL="off" ;;
esac

export BACKEND_URL PORT BACKEND_HOST BACKEND_SSL

# An explicit allowlist: a bare `envsubst` would also expand nginx's own
# runtime variables ($host, $scheme, $proxy_add_x_forwarded_for) to empty
# strings and quietly break proxying.
envsubst '${BACKEND_URL} ${PORT} ${BACKEND_HOST} ${BACKEND_SSL}' \
    < /etc/nginx/luna.conf.template \
    > /etc/nginx/conf.d/default.conf

echo "luna: proxying /api -> ${BACKEND_URL} (Host: ${BACKEND_HOST}, tls: ${BACKEND_SSL}) on :${PORT}"
