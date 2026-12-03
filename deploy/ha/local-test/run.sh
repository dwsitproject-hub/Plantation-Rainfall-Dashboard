#!/usr/bin/env bash
# Two-node HA test on one machine (guideline step 3 gate), with Docker only.
#
#   deploy/ha/local-test/run.sh          build, start, run every check, leave it running
#   deploy/ha/local-test/run.sh down     remove the containers, network and test data
#
# PostgreSQL + Redis + backend-1 + backend-2 (API only) + frontend (nginx spreading /api over
# both backends), on the pinned subnet from compose.env. Checks: API-only backends, a session
# made on one node works on the other, a backend stopped mid-use costs no request, killed
# database sessions, the shared sign-in throttle (and sign-in with Redis stopped), graceful
# stop time, and the scheduled refresh claimed by exactly one node.
set -uo pipefail

here=$(cd "$(dirname "$0")" && pwd)
ha=$(cd "$here/.." && pwd)
repo=$(cd "$ha/../.." && pwd)
native() { if command -v cygpath >/dev/null; then cygpath -m "$1"; else echo "$1"; fi; }
settings=$(native "$here")
export RAINFALL_SETTINGS_DIR=$settings
dc() {
    docker compose --env-file "$settings/compose.env" -f "$(native "$ha/docker-compose.backend.yml")" \
        -f "$(native "$ha/docker-compose.frontend.yml")" -f "$settings/docker-compose.deps.yml" "$@"
}

if [ "${1:-}" = down ]; then
    dc down -v --remove-orphans
    rm -f "$here/backend.env"
    rmdir "$here/certs" 2>/dev/null || true
    exit 0
fi

FE=http://localhost:8071
BE1=http://localhost:15071
BE2=http://localhost:15072
failures=0
pass() { echo "PASS  $*"; }
fail() { echo "FAIL  $*"; failures=$((failures + 1)); }
status() { curl -s -o /dev/null -w '%{http_code}' "$@"; }
psql_q() { dc exec -T postgres psql -U rainfall_app -d plantation_rainfall -tAc "$1"; }
wait_healthy() {
    for _ in $(seq 1 60); do
        local id state
        id=$(dc ps -q "$1")
        state=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{end}}' "$id" 2>/dev/null)
        [ "$state" = healthy ] && return 0
        sleep 2
    done
    echo "$1 did not become healthy"; dc logs --tail 30 "$1"; return 1
}
login() {  # login <base url> <cookie jar> <email> <password> [visitor ip] -> HTTP status
    local origin=$1
    curl -s -o /dev/null -w '%{http_code}' -c "$2" -X POST "$1/api/login" \
        -H 'Content-Type: application/json' -H 'X-Requested-With: fetch' -H "Origin: $origin" \
        ${5:+-H "X-Real-IP: $5"} --data "{\"email\":\"$3\",\"password\":\"$4\"}"
}

# The scheduled refresh slot: one minute ago in the image's time zone (Asia/Jakarta, UTC+7).
slot=$(date -u -d "@$(( $(date +%s) + 7 * 3600 - 60 ))" +%H:%M)
sed "s/@REFRESH_TIMES@/$slot/" "$here/backend.env.template" > "$here/backend.env"

echo "== Building images"
docker build -q -t plantation-rainfall-backend:hatest -f "$(native "$repo/backend/Dockerfile")" "$(native "$repo")" >/dev/null || exit 1
docker build -q -t plantation-rainfall-frontend:hatest "$(native "$repo/frontend")" >/dev/null || exit 1

echo "== Starting PostgreSQL and Redis, applying the schema once"
dc up -d postgres redis && wait_healthy postgres && wait_healthy redis || exit 1
dc run --rm -T --no-deps backend-1 python -m backend.database.init_db || exit 1
dc run --rm -T --no-deps backend-1 python -c "
from backend.auth import service
from backend.database import auth_repository
if not auth_repository.get_login('ha.tester@example.com'):
    service.create_user(None, {'email': 'ha.tester@example.com', 'fullName': 'HA Tester',
                               'role': 'admin', 'password': 'Local-HA-test-2026'})
print('test user ready')" || exit 1

echo "== Starting backend-1, backend-2 and the frontend (refresh slot $slot)"
dc up -d backend-1 backend-2 frontend || exit 1
wait_healthy backend-1 && wait_healthy backend-2 && wait_healthy frontend || exit 1

echo; echo "== Checks"
[ "$(status "$FE/health")" = 200 ] && pass "frontend /health 200" || fail "frontend /health"
[ "$(status -I "$FE/health")" = 200 ] && pass "frontend HEAD /health 200 (ALB check)" || fail "frontend HEAD /health"
[ "$(status "$FE/")" = 302 ] && pass "frontend / redirects to sign-in" || fail "frontend / should redirect"
for be in "$BE1" "$BE2"; do
    [ "$(status "$be/")" = 404 ] && pass "$be/ is 404 (API only)" || fail "$be/ should be 404"
    [ "$(status "$be/dashboard.html")" = 404 ] && pass "$be/dashboard.html is 404" || fail "$be/dashboard.html should be 404"
    [ "$(status "$be/health/ready")" = 200 ] && pass "$be/health/ready 200" || fail "$be/health/ready"
done

jar=$(mktemp)
[ "$(login "$FE" "$jar" ha.tester@example.com Local-HA-test-2026)" = 200 ] && pass "sign-in through the frontend" || fail "sign-in through the frontend"
[ "$(status -b "$jar" "$BE1/api/me")" = 200 ] && [ "$(status -b "$jar" "$BE2/api/me")" = 200 ] \
    && pass "the same session works on backend-1 and backend-2 (sessions in PostgreSQL)" \
    || fail "session not shared between nodes"

ip=203.0.113.$((RANDOM % 250 + 1))
for i in $(seq 1 20); do
    be=$BE1; [ $((i % 2)) = 0 ] && be=$BE2
    login "$be" /dev/null nobody@example.com Wrong-password-1 "$ip" >/dev/null
done
a=$(login "$BE1" /dev/null nobody@example.com Wrong-password-1 "$ip")
b=$(login "$BE2" /dev/null nobody@example.com Wrong-password-1 "$ip")
[ "$a" = 429 ] && [ "$b" = 429 ] && pass "20 failed sign-ins split over both nodes block the address on both (Redis)" \
    || fail "shared throttle: node answers $a / $b, expected 429 / 429"

echo "   stopping Redis"
dc stop redis >/dev/null 2>&1
jar2=$(mktemp)
[ "$(login "$FE" "$jar2" ha.tester@example.com Local-HA-test-2026)" = 200 ] \
    && pass "sign-in still works with Redis stopped (falls back to memory)" || fail "sign-in with Redis stopped"
[ "$(status "$BE1/health/ready")" = 200 ] && pass "backend stays ready with Redis stopped" || fail "Redis made a backend unready"
dc start redis >/dev/null 2>&1

echo "   killing the app's database sessions"
psql_q "SELECT count(pg_terminate_backend(pid)) FROM pg_stat_activity WHERE application_name = 'plantation-rainfall'" >/dev/null
sleep 2
c1=$(status -b "$jar" "$BE1/api/me"); c2=$(status -b "$jar" "$BE2/api/me")
[ "$c1" = 200 ] && [ "$c2" = 200 ] && pass "first request after killed DB sessions works on both nodes" \
    || fail "after killed DB sessions: $c1 / $c2"

echo "   80 requests through the frontend while backend-1 stops"
bad=0
for i in $(seq 1 80); do
    [ "$i" = 15 ] && { dc stop backend-1 >/dev/null 2>&1 & }
    code=$(status -b "$jar" "$FE/api/me")
    [ "$code" = 200 ] || bad=$((bad + 1))
    sleep 0.15
done
wait
[ "$bad" = 0 ] && pass "80 of 80 requests succeeded while backend-1 stopped" || fail "$bad of 80 requests failed during failover"
dc logs backend-1 2>&1 | grep -q "Stopping: readiness now fails" && pass "backend-1 stopped gracefully (readiness failed first)" \
    || fail "no graceful-stop log on backend-1"

start=$(date +%s); dc stop backend-2 >/dev/null 2>&1; took=$(( $(date +%s) - start ))
[ "$took" -le 25 ] && pass "backend-2 stopped in ${took} s (limit 25)" || fail "backend-2 took ${took} s to stop"
dc start backend-1 backend-2 >/dev/null 2>&1
wait_healthy backend-1 && wait_healthy backend-2

echo "   waiting for the $slot refresh (outside sources blocked, so it fails fast)"
for _ in $(seq 1 90); do
    [ "$(psql_q "SELECT count(*) FROM rainfall.refresh_schedule_slot WHERE finished_at IS NOT NULL")" -ge 1 ] && break
    sleep 2
done
claims=$(psql_q "SELECT count(*) || ' slot(s), ' || coalesce(sum(attempts), 0) || ' claim(s)' FROM rainfall.refresh_schedule_slot")
runs=$( (dc logs backend-1; dc logs backend-2) 2>&1 | grep -c "running the .* refresh")
[ "$runs" = 1 ] && [ "$claims" = "1 slot(s), 1 claim(s)" ] && pass "the scheduled refresh ran on exactly one node ($claims)" \
    || fail "scheduled refresh: $runs run(s), $claims"

echo; echo "== In-image HA check (backend-1; TLS and Redis TLS are expected to differ locally)"
dc exec -T backend-1 python -m backend.ha_check --nodes http://backend-1:8000,http://backend-2:8000

rm -f "$jar" "$jar2"
echo
[ "$failures" = 0 ] && echo "Two-node test PASSED. Remove with: $0 down" || echo "Two-node test: $failures check(s) FAILED."
exit "$failures"
