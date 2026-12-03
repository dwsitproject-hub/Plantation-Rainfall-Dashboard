#!/usr/bin/env bash
# docker compose for this app's HA files, with the settings kept outside the code checkout.
#
#   deploy/ha/dc.sh be ps                    backend node (docker-compose.backend.yml)
#   deploy/ha/dc.sh fe logs -f frontend      frontend node (docker-compose.frontend.yml)
#   RAINFALL_SETTINGS_DIR=/opt/plantation-rainfall-pilot deploy/ha/dc.sh be ps     (pilot)
#
# Settings folder (default /opt/plantation-rainfall): compose.env, backend.env, frontend.env.
set -euo pipefail

here=$(cd "$(dirname "$0")" && pwd)
settings=${RAINFALL_SETTINGS_DIR:-/opt/plantation-rainfall}
role=${1:-}
case "$role" in
    be) file=docker-compose.backend.yml ;;
    fe) file=docker-compose.frontend.yml ;;
    *) echo "usage: $0 be|fe <docker compose arguments>" >&2; exit 2 ;;
esac
shift
if [ ! -f "$settings/compose.env" ]; then
    echo "Missing $settings/compose.env (copy deploy/ha/compose.env.example)" >&2
    exit 1
fi
# compose.env names RAINFALL_SETTINGS_DIR too; this folder wins so the files always match.
export RAINFALL_SETTINGS_DIR=$settings
exec docker compose --env-file "$settings/compose.env" -f "$here/$file" "$@"
