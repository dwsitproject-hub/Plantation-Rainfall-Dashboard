#!/bin/sh
# Plantation Rainfall frontend: write the backend upstream and the visitor-address rules.
# Runs at container start (nginx image /docker-entrypoint.d/), after the config template.
#
#   BACKEND_SERVERS     High availability: the backends as host:port, comma or space separated,
#                       e.g. the ALB internal listener's Zone A and Zone B addresses
#                       "172.28.92.68:13070,172.28.103.207:13070". A request that fails on one
#                       (refused, timeout, 502/503/504) is retried once on the next; a POST only
#                       when it never reached the backend.
#   BACKEND_URL         One backend (used when BACKEND_SERVERS is empty), e.g. http://backend:8000.
#   TRUSTED_PROXY_CIDR  Proxies allowed to report the visitor address, comma or space separated
#                       (production behind the ALB: 172.28.80.0/20,172.28.96.0/20).
#   REAL_IP_HEADER      Header that carries it: X-Real-IP (host nginx) or X-Forwarded-For (ALB).
#   BACKEND_KEEPALIVE_TIMEOUT  Idle keep-alive to the backends; must stay shorter than the load
#                       balancer's idle timeout (ALB 75 s), or a POST may hit a closed connection.
set -eu

out=${UPSTREAM_CONF:-/etc/nginx/conf.d/00-backend.conf}
servers=$(echo "${BACKEND_SERVERS:-}" | tr ',' ' ')
if [ -z "$(echo "$servers" | tr -d ' ')" ]; then
    url="${BACKEND_URL:?Set BACKEND_SERVERS or BACKEND_URL}"
    case "$url" in
        http://*) ;;
        *) echo "BACKEND_URL must start with http:// (got $url)" >&2; exit 1 ;;
    esac
    servers=${url#http://}
    servers=${servers%%/*}
fi

{
    echo "# Written by 40-backend-upstream.sh at container start."
    echo "upstream rainfall_backend {"
    for server in $servers; do
        echo "    server $server;"
    done
    echo "    keepalive 16;"
    echo "    keepalive_timeout ${BACKEND_KEEPALIVE_TIMEOUT:-10s};"
    echo "}"
    for cidr in $(echo "${TRUSTED_PROXY_CIDR:-127.0.0.1/32}" | tr ',' ' '); do
        echo "set_real_ip_from $cidr;"
    done
    echo "real_ip_header ${REAL_IP_HEADER:-X-Real-IP};"
    echo "real_ip_recursive on;"
} > "$out"

echo "40-backend-upstream.sh: backends: $servers"
