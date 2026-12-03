#!/usr/bin/env bash
# Copy the production database into the (empty) pilot database for the Zone B pilot.
#
#   deploy/ha/copy-db.sh            settings from /opt/plantation-rainfall-pilot/copy-db.env
#
# copy-db.env (not a secret; passwords are asked, input hidden):
#   SOURCE_HOST=<production RDS host>   SOURCE_DB=plantation_rainfall   SOURCE_USER=rainfall_app
#   TARGET_HOST=<staging RDS host>      TARGET_DB=plantation_rainfall_pilot  TARGET_USER=rainfall_app
#
# Create the empty target database first (RDS console, owner = TARGET_USER). The script
# refuses a target that is not empty or whose name has no "pilot" in it, stops on the first
# real restore error, clears copied sign-in sessions and refresh claims, and deletes the dump.
# pg_dump/pg_restore run in a postgres:18 container on the host network (no local client and
# no Docker bridge network in the way).
set -euo pipefail

settings=${RAINFALL_SETTINGS_DIR:-/opt/plantation-rainfall-pilot}
# shellcheck disable=SC1091
. "$settings/copy-db.env"
: "${SOURCE_HOST:?} ${SOURCE_DB:?} ${SOURCE_USER:?} ${TARGET_HOST:?} ${TARGET_DB:?} ${TARGET_USER:?}"
case "$TARGET_DB" in *pilot*) ;; *) echo "TARGET_DB must be a pilot database (name contains 'pilot')." >&2; exit 1 ;; esac
if [ "$SOURCE_HOST" = "$TARGET_HOST" ] && [ "$SOURCE_DB" = "$TARGET_DB" ]; then
    echo "Source and target are the same database." >&2; exit 1
fi

read -rsp "Password for $SOURCE_USER@$SOURCE_HOST (production, read): " SOURCE_PASSWORD; echo
read -rsp "Password for $TARGET_USER@$TARGET_HOST (pilot): " TARGET_PASSWORD; echo
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
pg() {  # pg <password> <command...>
    local password=$1; shift
    docker run --rm --network host -e PGPASSWORD="$password" -e PGSSLMODE=require \
        -v "$work:/dump" postgres:18-alpine "$@"
}

tables=$(pg "$TARGET_PASSWORD" psql -h "$TARGET_HOST" -U "$TARGET_USER" -d "$TARGET_DB" -tAc \
    "SELECT count(*) FROM information_schema.tables WHERE table_schema = 'rainfall'")
if [ "$tables" != 0 ]; then
    echo "Target $TARGET_DB already has $tables tables in schema rainfall: drop and recreate it first." >&2
    exit 1
fi

echo "== Dumping $SOURCE_DB (schema rainfall)"
pg "$SOURCE_PASSWORD" pg_dump -h "$SOURCE_HOST" -U "$SOURCE_USER" -d "$SOURCE_DB" \
    -n rainfall -Fc --no-owner --no-acl -f /dump/rainfall.dump
echo "== Restoring into $TARGET_DB"
pg "$TARGET_PASSWORD" pg_restore -h "$TARGET_HOST" -U "$TARGET_USER" -d "$TARGET_DB" \
    --no-owner --no-acl --exit-on-error /dump/rainfall.dump
echo "== Clearing copied sessions, Hub sign-in requests and refresh claims"
pg "$TARGET_PASSWORD" psql -h "$TARGET_HOST" -U "$TARGET_USER" -d "$TARGET_DB" -v ON_ERROR_STOP=1 -c \
    "TRUNCATE rainfall.app_session, rainfall.sso_login_request;
     DO \$\$ BEGIN IF to_regclass('rainfall.refresh_schedule_slot') IS NOT NULL THEN
         DELETE FROM rainfall.refresh_schedule_slot; END IF; END \$\$;"
echo "Copied. The dump was deleted. Next: deploy/ha/release.sh be <branch> (applies any new schema)."
