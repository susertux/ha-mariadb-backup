#!/bin/sh
set -eu

PROJECT_DIR=$(CDPATH= cd -P "$(dirname "$0")/.." && pwd)
export PYTHONPATH="$PROJECT_DIR/addons/ha-mariadb-backup${PYTHONPATH:+:$PYTHONPATH}"

# Tests sollen nicht von ambienten Shell-Variablen abhängen.
unset FAKE_DUMP_ARGV_FILE FAKE_DUMP_SLEEP FAKE_DUMP_FAIL FAKE_DUMP_WARN FAKE_DUMP_STDERR || true
unset FAKE_DUMP_DDL_FAIL FAKE_DUMP_MISSING_DDL FAKE_DUMP_EMPTY_DDL FAKE_DUMP_SANDBOX || true
unset FAKE_MARIADB_ARGV_FILE FAKE_MARIADB_FAIL FAKE_MARIADB_EMPTY || true
unset FAKE_MARIADB_GRANTS_MODE FAKE_MARIADB_ACTIVE_ROLE || true
unset HA_MARIADB_BACKUP_CONFIG HA_MARIADB_BACKUP_DB_PASSWORD || true
unset HA_MARIADB_BACKUP_DB_PASSWORD_FILE || true
unset HA_MARIADB_BACKUP_DUMP_BINARY HA_MARIADB_BACKUP_MARIADB_BINARY || true
unset HA_MARIADB_BACKUP_TARGET_ROOTS || true

for script in "$PROJECT_DIR"/scripts/*.sh "$PROJECT_DIR"/addons/ha-mariadb-backup/*.sh; do
    [ -f "$script" ] || continue
    sh -n "$script"
done

python3 - "$PROJECT_DIR" <<'PY'
import json
from pathlib import Path
import sys

root = Path(sys.argv[1])
for relative in ("repository.json", "examples/options.json", "examples/options.demo.json"):
    with (root / relative).open(encoding="utf-8") as handle:
        json.load(handle)
    print(f"JSON OK: {relative}")
try:
    import yaml
except ImportError as error:
    raise SystemExit("PyYAML wird für die lokale YAML-Syntaxprüfung benötigt") from error
with (root / "addons/ha-mariadb-backup/config.yaml").open(encoding="utf-8") as handle:
    config = yaml.safe_load(handle)
assert config["slug"] == "ha-mariadb-backup"
assert config["version"]
print("YAML OK: addons/ha-mariadb-backup/config.yaml (keine Supervisor-Validierung)")
PY

python3 -m compileall -q "$PROJECT_DIR/addons/ha-mariadb-backup/app" "$PROJECT_DIR/tests"
python3 -m py_compile \
    "$PROJECT_DIR/scripts/fake-mariadb.py" \
    "$PROJECT_DIR/scripts/fake-mariadb-dump.py" \
    "$PROJECT_DIR/scripts/sanitize-supervisor-backup.py"
python3 -m unittest discover -s "$PROJECT_DIR/tests" -v
