#!/bin/sh
# Simuliert den reduzierten Einzelkonto-Dump ohne echte DB-Zugänge.
set -eu

PROJECT_DIR=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd)
CONFIG="${1:-$PROJECT_DIR/examples/options.demo.json}"

# Eine neue Demo soll nicht von ambienten Testvariablen beeinflusst werden.
unset FAKE_DUMP_ARGV_FILE FAKE_DUMP_SLEEP FAKE_DUMP_FAIL FAKE_DUMP_WARN FAKE_DUMP_STDERR || true
unset FAKE_DUMP_DDL_FAIL FAKE_DUMP_MISSING_DDL FAKE_DUMP_EMPTY_DDL FAKE_DUMP_SANDBOX || true
unset FAKE_MARIADB_ARGV_FILE FAKE_MARIADB_FAIL FAKE_MARIADB_EMPTY || true
unset FAKE_MARIADB_GRANTS_MODE FAKE_MARIADB_ACTIVE_ROLE || true
unset HA_MARIADB_BACKUP_DB_PASSWORD HA_MARIADB_BACKUP_DB_PASSWORD_FILE || true
unset HA_MARIADB_BACKUP_MARIADB_BINARY || true

DEMO_SECRET_DIR=$(mktemp -d /tmp/ha-mariadb-backup-secrets.XXXXXX)
trap 'rm -r -- "$DEMO_SECRET_DIR" 2>/dev/null || true' EXIT HUP INT TERM
chmod 0700 "$DEMO_SECRET_DIR"
printf '%s' 'local-test-only' > "$DEMO_SECRET_DIR/data.password"
chmod 0600 "$DEMO_SECRET_DIR/data.password"

export PYTHONPATH="$PROJECT_DIR/addons/ha-mariadb-backup${PYTHONPATH:+:$PYTHONPATH}"
export HA_MARIADB_BACKUP_TARGET_ROOTS="${HA_MARIADB_BACKUP_TARGET_ROOTS:-/tmp}"
export HA_MARIADB_BACKUP_DUMP_BINARY="$PROJECT_DIR/scripts/fake-mariadb-dump.py"
export HA_MARIADB_BACKUP_MARIADB_BINARY="$PROJECT_DIR/scripts/fake-mariadb.py"
export HA_MARIADB_BACKUP_DB_PASSWORD_FILE="$DEMO_SECRET_DIR/data.password"

python3 -m app --config "$CONFIG" --once
