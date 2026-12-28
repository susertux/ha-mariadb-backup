#!/usr/bin/env python3
"""Nur für lokale Tests: simuliert Dump-Ausgaben und Scope-Flags."""

import os
import subprocess
import sys
import time
from pathlib import Path


is_ddl = "--no-data" in sys.argv
if os.environ.get("FAKE_DUMP_ARGV_FILE"):
    with Path(os.environ["FAKE_DUMP_ARGV_FILE"]).open("a", encoding="utf-8") as handle:
        handle.write("\n".join(sys.argv) + "\n---\n")

if os.environ.get("FAKE_DUMP_GRANDCHILD"):
    child = (
        "import os,time; "
        "from pathlib import Path; "
        "Path(os.environ['FAKE_DUMP_GRANDCHILD_PID_FILE']).write_text(str(os.getpid())); "
        "time.sleep(30)"
    )
    subprocess.Popen([sys.executable, "-c", child])
    sys.exit(0)

if os.environ.get("FAKE_DUMP_SLEEP"):
    time.sleep(float(os.environ["FAKE_DUMP_SLEEP"]))

if os.environ.get("FAKE_DUMP_STDERR"):
    print(os.environ["FAKE_DUMP_STDERR"], file=sys.stderr)

if os.environ.get("FAKE_DUMP_FAIL") or (
    is_ddl and os.environ.get("FAKE_DUMP_DDL_FAIL")
):
    print("simulierter Fehler: Datenbank nicht erreichbar", file=sys.stderr)
    sys.exit(1)

if os.environ.get("FAKE_DUMP_WARN") and not is_ddl:
    print("simulierte Warnung bei Exit 0", file=sys.stderr)

if os.environ.get("FAKE_DUMP_SANDBOX"):
    print("/*!999999\\- enable the sandbox mode */")

if is_ddl and os.environ.get("FAKE_DUMP_DDL_FLOOD_BYTES"):
    sys.stdout.buffer.write(b"X" * int(os.environ["FAKE_DUMP_DDL_FLOOD_BYTES"]))
    sys.exit(0)

if is_ddl:
    if not os.environ.get("FAKE_DUMP_EMPTY_DDL") and not os.environ.get("FAKE_MARIADB_EMPTY"):
        print("-- ausschließlich simulierte DDL-Testdaten")
        if not os.environ.get("FAKE_DUMP_MISSING_DDL"):
            print("CREATE DEFINER=`root`@`localhost` TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1;")
            print("CREATE DEFINER=`root`@`localhost` PROCEDURE `procedure_one` BEGIN SELECT 1; END;")
            print("CREATE DEFINER=`root`@`localhost` EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1;")
    sys.exit(0)

print("-- MariaDB Backup: ausschließlich simulierte Testdaten")
print("CREATE DATABASE IF NOT EXISTS `homeassistant`;")
print("USE `homeassistant`;")
print("CREATE TABLE IF NOT EXISTS `backup_test` (`id` INT PRIMARY KEY, `value` TEXT);")
print("INSERT INTO `backup_test` VALUES (1, 'lokaler Test'), (2, 'keine echten Daten');")
print("CREATE VIEW `backup_view` AS SELECT `id`, `value` FROM `backup_test`;")
if "--skip-triggers" not in sys.argv:
    print("CREATE TRIGGER `trigger_one` BEFORE INSERT ON `backup_test` FOR EACH ROW SET @x = 1;")
if "--skip-routines" not in sys.argv:
    print("CREATE PROCEDURE `procedure_one` BEGIN SELECT 1; END;")
if "--skip-events" not in sys.argv:
    print("CREATE EVENT `event_one` ON SCHEDULE EVERY 1 DAY DO SELECT 1;")
