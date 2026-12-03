#!/usr/bin/env bash
# Read-only checks before the first start on a server (changes nothing).
#
#   deploy/ha/preflight.sh be       backend server
#   deploy/ha/preflight.sh fe       frontend server
#   RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot deploy/ha/preflight.sh be   (pilot)
#
# Fails on unfilled settings, a taken port, a Docker subnet that clashes with a route or
# another Docker network, and missing access to the database, Redis, the Hub or the Internet.
# Warns about leftovers from a cloned server (containers, cron lines, host nginx sites).
set -uo pipefail

settings=${RAINFALL_SETTINGS_DIR:-/opt/plantation-rainfall}
role=${1:-}
case "$role" in be|fe) ;; *) echo "usage: $0 be|fe" >&2; exit 2 ;; esac
failed=0
pass() { echo "PASS  $*"; }
warn() { echo "WARN  $*"; }
fail() { echo "FAIL  $*"; failed=1; }
setting() { grep -E "^$1=" "$2" 2>/dev/null | tail -1 | cut -d= -f2-; }
tcp() { timeout 5 bash -c "exec 3<>/dev/tcp/$1/$2" 2>/dev/null; }

# ---- settings files -----------------------------------------------------------------
files="compose.env"
[ "$role" = be ] && files="$files backend.env" || files="$files frontend.env"
for file in $files; do
    if [ ! -f "$settings/$file" ]; then
        fail "$settings/$file is missing (copy deploy/ha/$file.example)"
    elif grep -q REPLACE_ME "$settings/$file"; then
        fail "$settings/$file still has REPLACE_ME values"
    else
        pass "$settings/$file filled"
    fi
done
[ -f "$settings/compose.env" ] || { echo "Stopping: no compose.env"; exit 1; }
compose="$settings/compose.env"
project=$(setting COMPOSE_PROJECT_NAME "$compose")
subnet=$(setting RAINFALL_SUBNET "$compose")

# ---- ports ------------------------------------------------------------------------------
if [ "$role" = be ]; then
    ports="$(setting BACKEND_PORT_1 "$compose") $(setting BACKEND_PORT_2 "$compose")"
else
    ports="$(setting FRONTEND_PORT "$compose")"
fi
for port in $ports; do
    port=${port##*:}
    if [ -z "$(ss -ltnH "sport = :$port" 2>/dev/null)" ]; then
        pass "port $port is free"
    elif docker ps --filter "label=com.docker.compose.project=$project" --format '{{.Ports}}' | grep -q ":$port->"; then
        pass "port $port is held by this app ($project)"
    else
        fail "port $port is taken: $(ss -ltnpH "sport = :$port" | head -1)"
    fi
done

# ---- Docker subnet vs routes and other Docker networks --------------------------------
routes=$(ip -o -4 route show | awk '{print $1}' | grep -v '^default$')
others=$(docker network ls -q | xargs -r docker network inspect \
    -f '{{.Name}} {{range .IPAM.Config}}{{.Subnet}} {{end}}' 2>/dev/null | grep -v "^${project}_rainfall ")
python3 - "$subnet" "$routes" "$others" <<'PY'
import ipaddress, sys
subnet, routes, others = sys.argv[1], sys.argv[2].split(), sys.argv[3].splitlines()
try:
    net = ipaddress.ip_network(subnet)
except ValueError:
    print(f"FAIL  RAINFALL_SUBNET {subnet!r} is not a network"); sys.exit(1)
bad = []
if net.overlaps(ipaddress.ip_network("172.16.0.0/12")):
    bad.append("the VPC range 172.16.0.0/12")
for route in routes:
    try:
        if net.overlaps(ipaddress.ip_network(route, strict=False)) and str(net) != route:
            bad.append(f"route {route}")
    except ValueError:
        pass
for line in others:
    name, *subnets = line.split()
    for other in subnets:
        try:
            if net.overlaps(ipaddress.ip_network(other, strict=False)):
                bad.append(f"Docker network {name} ({other})")
        except ValueError:
            pass
print(f"FAIL  {subnet} overlaps " + ", ".join(bad) if bad else f"PASS  Docker subnet {subnet} clashes with nothing")
sys.exit(1 if bad else 0)
PY
[ $? -eq 0 ] || failed=1
for line in $(echo "$others" | awk '{for (i = 2; i <= NF; i++) print $i}'); do
    case "$line" in 172.1[6-9].*|172.2[0-9].*|172.3[01].*)
        warn "another Docker network uses $line (inside the VPC range): routes to RDS, the Synology or the office may be hidden" ;;
    esac
done

# ---- outside systems --------------------------------------------------------------------
if [ "$role" = be ]; then
    env="$settings/backend.env"
    host=$(setting DATABASE_HOST "$env"); port=$(setting DATABASE_PORT "$env")
    tcp "$host" "${port:-5432}" && pass "database $host:${port:-5432} reachable" \
        || fail "database $host:${port:-5432} not reachable (RDS whitelist must include this server)"
    redis=$(setting REDIS_URL "$env")
    if [ -n "$redis" ]; then
        hostport=$(python3 -c 'import sys, urllib.parse as u; p = u.urlparse(sys.argv[1]); print(p.hostname, p.port or 6379)' "$redis")
        tcp $hostport && pass "Redis ${hostport/ /:} reachable" \
            || fail "Redis ${hostport/ /:} not reachable (Redis whitelist must include this server)"
    else
        warn "REDIS_URL empty: the sign-in throttle is per node"
    fi
    if [ "$(setting SSO_ENABLED "$env")" = true ]; then
        hub=$(python3 -c 'import sys, urllib.parse as u; print(u.urlparse(sys.argv[1]).hostname)' "$(setting SSO_DISCOVERY_URL "$env")")
        getent hosts "$hub" >/dev/null && pass "DWS Hub name $hub resolves" \
            || fail "DWS Hub name $hub does not resolve on this server (internal DNS needed; no extra_hosts pin)"
    fi
    for url in https://api.open-meteo.com https://archive-api.open-meteo.com "$(setting SYNCERA_PROD_BASE_URL "$env")"; do
        curl -sS -m 10 -o /dev/null "$url" 2>/dev/null && pass "Internet: $url" \
            || fail "no access to $url (NAT SNAT for this vSwitch; Syncera may allow-list source IPs)"
    done
else
    for server in $(setting BACKEND_SERVERS "$settings/frontend.env" | tr ',' ' '); do
        tcp "${server%:*}" "${server##*:}" && pass "backend $server reachable" \
            || fail "backend $server not reachable (ALB internal listener and its security group)"
    done
fi

# ---- leftovers from a cloned server --------------------------------------------------------
foreign=$(docker ps --format '{{.Names}}' | grep -v "^${project}-" || true)
[ -z "$foreign" ] && pass "no other containers running" \
    || warn "other containers are running (cloned from Zone A?): $(echo $foreign | tr '\n' ' ')"
if crontab -l 2>/dev/null | grep -v '^#' | grep -q .; then
    warn "crontab has entries (check for copied production jobs): $(crontab -l | grep -v '^#' | grep -c .) line(s)"
else
    pass "crontab is empty"
fi
if systemctl is-active --quiet nginx 2>/dev/null; then
    warn "host nginx is running (a clone may serve production sites here)"
fi

echo
[ "$failed" = 0 ] && echo "Pre-flight passed." || echo "Pre-flight FAILED: fix the FAIL lines first."
exit "$failed"
