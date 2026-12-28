#!/bin/sh
set -eu

PROJECT_DIR=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd)
if [ "$#" -gt 0 ]; then
    CONFIG=$1
    shift
else
    CONFIG="$PROJECT_DIR/examples/options.demo.json"
fi

export PYTHONPATH="$PROJECT_DIR/addons/ha-mariadb-backup${PYTHONPATH:+:$PYTHONPATH}"
export HA_MARIADB_BACKUP_TARGET_ROOTS="${HA_MARIADB_BACKUP_TARGET_ROOTS:-/tmp}"

exec python3 -m app --config "$CONFIG" "$@"
