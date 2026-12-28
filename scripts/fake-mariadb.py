#!/usr/bin/env python3
"""Lokaler Fake für Grants und die kleine information_schema-Inventur."""

import os
import sys
from pathlib import Path


def argv_value(name: str) -> str:
    prefix = name + "="
    for argument in sys.argv:
        if argument.startswith(prefix):
            return argument[len(prefix) :]
    return ""


def client_user() -> str:
    path = argv_value("--defaults-extra-file")
    if not path:
        return ""
    try:
        for line in Path(path).read_text(encoding="utf-8").splitlines():
            if line.startswith("user="):
                return line.split("=", 1)[1].strip().strip('"')
    except OSError:
        pass
    return ""


def emit_grants(user: str) -> None:
    mode = os.environ.get("FAKE_MARIADB_GRANTS_MODE", "")
    grantee = "other" if mode == "wrong-grantee" else user
    if user in {"backup", "ha_backup"}:
        if mode == "missing":
            print(f"GRANT USAGE ON *.* TO '{grantee}'@'localhost'")
            return
        if mode == "wide":
            print(f"GRANT ALL PRIVILEGES ON *.* TO '{grantee}'@'localhost'")
            return
        print(f"GRANT USAGE ON *.* TO '{grantee}'@'localhost'")
        suffix = " WITH GRANT OPTION" if mode == "grant-option" else ""
        print(
            f"GRANT SELECT, SHOW VIEW ON `homeassistant`.* "
            f"TO '{grantee}'@'localhost'{suffix}"
        )
        return
    if mode == "missing":
        print(f"GRANT USAGE ON *.* TO '{grantee}'@'localhost'")
        return
    print(f"GRANT USAGE ON *.* TO '{grantee}'@'localhost'")
    suffix = " WITH GRANT OPTION" if mode == "grant-option" else ""
    print(
        f"GRANT SELECT, SHOW VIEW, TRIGGER, EVENT ON `homeassistant`.* "
        f"TO '{grantee}'@'localhost'{suffix}"
    )
    print(f"GRANT SHOW CREATE ROUTINE ON *.* TO '{grantee}'@'localhost'")


def main() -> int:
    log = os.environ.get("FAKE_MARIADB_ARGV_FILE")
    if log:
        with Path(log).open("a", encoding="utf-8") as handle:
            handle.write("\n".join(sys.argv) + "\n---\n")
    if os.environ.get("FAKE_MARIADB_FAIL"):
        print("simulierter Metadatenfehler", file=sys.stderr)
        return 1
    query = argv_value("--execute")
    if not query and "--execute" in sys.argv:
        index = sys.argv.index("--execute")
        query = sys.argv[index + 1] if index + 1 < len(sys.argv) else ""
    upper = query.upper()
    user = client_user()
    if os.environ.get("FAKE_MARIADB_FLOOD_BYTES"):
        sys.stdout.buffer.write(b"X" * int(os.environ["FAKE_MARIADB_FLOOD_BYTES"]))
        return 0
    if "CURRENT_ROLE" in upper:
        print("0" if os.environ.get("FAKE_MARIADB_ACTIVE_ROLE") else "1")
        return 0
    if "CURRENT_USER" in upper:
        if os.environ.get("FAKE_MARIADB_GRANTS_MODE") == "wrong-current-user":
            user = "other"
        print(f"{user}@localhost")
        return 0
    if "SHOW GRANTS" in upper:
        emit_grants(user)
        if os.environ.get("FAKE_MARIADB_GRANTS_MODE") == "role":
            print(f"GRANT `writer_role` TO '{user}'@'localhost'")
        return 0
    if os.environ.get("FAKE_MARIADB_EMPTY"):
        return 0
    if "INFORMATION_SCHEMA" in upper and "DEFINER" in upper:
        mode = os.environ.get("FAKE_MARIADB_DEFINER_MODE", "")
        if mode == "missing":
            return 0
        if mode == "malformed":
            print("PROCEDURE\t00\tXX")
            return 0
        account = "`other`@`localhost`" if mode == "mismatch" else "`root`@`localhost`"
        for object_type, name in (
            ("PROCEDURE", "procedure_one"),
            ("TRIGGER", "trigger_one"),
            ("EVENT", "event_one"),
        ):
            print(
                f"{object_type}\t{name.encode().hex()}\t{account.encode().hex()}"
            )
        return 0
    if "INFORMATION_SCHEMA.TRIGGERS" in upper:
        print(b"trigger_one".hex())
        return 0
    if "INFORMATION_SCHEMA.ROUTINES" in upper:
        print("PROCEDURE:" + b"procedure_one".hex())
        return 0
    if "INFORMATION_SCHEMA.EVENTS" in upper:
        print(b"event_one".hex())
        return 0
    print("unbekannte Fake-Abfrage", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
