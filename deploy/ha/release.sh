#!/usr/bin/env bash
# Rolling release on ONE server (run on each backend server, then each frontend server).
#
#   deploy/ha/release.sh be SIT                 build branch SIT, migrate once, replace
#                                               backend-1 then backend-2, each after the last is healthy
#   deploy/ha/release.sh be SIT --no-migrate    the same on the second backend server
#   deploy/ha/release.sh fe SIT                 build and replace the frontend
#   deploy/ha/release.sh be --rollback          back to the image kept as :prev
#
# Pilot: RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot deploy/ha/release.sh be SIT
# For a frontend in the ALB, first set its server weight to 0 (wait ~10 s), then back to 100.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
role=${1:-}
shift || true
ref="" migrate=1 rollback=0
for arg in "$@"; do
    case "$arg" in
        --no-migrate) migrate=0 ;;
        --rollback) rollback=1 ;;
        -*) echo "unknown option $arg" >&2; exit 2 ;;
        *) ref=$arg ;;
    esac
done
case "$role" in
    be) image=plantation-rainfall-backend; services="backend-1 backend-2" ;;
    fe) image=plantation-rainfall-frontend; services="frontend" ;;
    *) echo "usage: $0 be|fe [git-ref] [--no-migrate] | be|fe --rollback" >&2; exit 2 ;;
esac

dc() { "$here/dc.sh" "$role" "$@"; }

wait_healthy() {
    local id status
    id=$(dc ps -q "$1")
    for _ in $(seq 1 60); do
        status=$(docker inspect -f '{{if .State.Health}}{{.State.Health.Status}}{{else}}none{{end}}' "$id" 2>/dev/null || echo missing)
        case "$status" in
            healthy) echo "   $1 is healthy"; return 0 ;;
            unhealthy|missing) break ;;
        esac
        sleep 2
    done
    echo "   $1 is $status" >&2
    dc logs --tail 40 "$1" >&2 || true
    return 1
}

roll() {
    for service in $services; do
        echo "== Replacing $service"
        dc up -d --no-deps --force-recreate "$service"
        wait_healthy "$service" || return 1
    done
}

restore_previous() {
    if docker image inspect "$image:prev" >/dev/null 2>&1; then
        echo "== Rolling back to $image:prev"
        docker tag "$image:prev" "$image:current"
        roll
    else
        echo "No $image:prev image to roll back to." >&2
    fi
}

if [ "$rollback" = 1 ]; then
    restore_previous
    exit $?
fi

if [ -n "$ref" ]; then
    echo "== Updating the code checkout to $ref"
    git -C "$repo" fetch --prune origin
    git -C "$repo" checkout "$ref"
    git -C "$repo" pull --ff-only origin "$ref"
fi
commit=$(git -C "$repo" rev-parse HEAD)
tag=$(git -C "$repo" rev-parse --short=12 HEAD)

echo "== Building $image:$tag"
if [ "$role" = be ]; then
    docker build --build-arg "APP_RELEASE=$commit" -t "$image:$tag" -f "$repo/backend/Dockerfile" "$repo"
else
    docker build -t "$image:$tag" "$repo/frontend"
fi
if docker image inspect "$image:current" >/dev/null 2>&1; then
    docker tag "$image:current" "$image:prev"
fi
docker tag "$image:$tag" "$image:current"

if [ "$role" = be ] && [ "$migrate" = 1 ]; then
    echo "== Database schema (once per release, before any container is replaced)"
    if ! dc run --rm --no-deps -T backend-1 python -m backend.database.init_db; then
        echo "Schema step failed: nothing was replaced." >&2
        docker image inspect "$image:prev" >/dev/null 2>&1 && docker tag "$image:prev" "$image:current"
        exit 1
    fi
fi

if ! roll; then
    restore_previous || true
    exit 1
fi
echo "== Released $image:$tag ($commit)"
