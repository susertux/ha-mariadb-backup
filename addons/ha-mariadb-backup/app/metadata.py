"""Grants-Prüfung und Hilfsfunktionen für historische DDL-Manifeste."""

from __future__ import annotations

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from typing import Any


class MetadataError(ValueError):
    """Metadatenrechte oder DDL-Vollständigkeit sind nicht ausreichend."""


@dataclass(frozen=True)
class DefinerRecord:
    object_type: str
    object_name: str
    user: str
    host: str


@dataclass(frozen=True)
class MetadataInventory:
    triggers: tuple[str, ...] = ()
    routines: tuple[tuple[str, str], ...] = ()
    events: tuple[str, ...] = ()
    definers: tuple[DefinerRecord, ...] | None = None

    @property
    def counts(self) -> dict[str, int]:
        return {
            "triggers": len(self.triggers),
            "routines": len(self.routines),
            "events": len(self.events),
        }


def _decode_hex(value: str, *, allow_empty: bool = False) -> str:
    try:
        decoded = bytes.fromhex(value).decode("utf-8")
    except (ValueError, UnicodeDecodeError) as error:
        raise MetadataError("Ungültige Objektinventur") from error
    if (not decoded and not allow_empty) or any(
        ord(char) < 32 or ord(char) == 127 for char in decoded
    ):
        raise MetadataError("Ungültiger Objektname in der Inventur")
    return decoded


def _split_account(value: str) -> tuple[str, str]:
    candidate = value.strip()
    quote: str | None = None
    separator = -1
    index = 0
    while index < len(candidate):
        char = candidate[index]
        if quote is not None:
            if char == "\\":
                index += 2
                continue
            if char == quote:
                if index + 1 < len(candidate) and candidate[index + 1] == quote:
                    index += 2
                    continue
                quote = None
            index += 1
            continue
        if char in {"`", "'", '"'}:
            quote = char
        elif char == "@":
            if separator >= 0:
                raise MetadataError("Mehrdeutiger DEFINER-Account")
            separator = index
        index += 1
    if quote is not None or separator <= 0 or separator >= len(candidate) - 1:
        raise MetadataError("Ungültiger DEFINER-Account")
    return candidate[:separator], candidate[separator + 1 :]


def _parse_account_part(value: str) -> str:
    candidate = value.strip()
    if not candidate:
        raise MetadataError("Leerer DEFINER-Account-Bestandteil")
    if candidate[0] not in {"`", "'", '"'}:
        if any(char.isspace() or char in {"`", "'", '"', "\\", "@"} for char in candidate):
            raise MetadataError("Ungültiger unquotierter DEFINER-Account")
        decoded = candidate
    else:
        quote = candidate[0]
        if len(candidate) < 2 or candidate[-1] != quote:
            raise MetadataError("Nicht abgeschlossener DEFINER-Account")
        inner = candidate[1:-1]
        chars: list[str] = []
        index = 0
        while index < len(inner):
            char = inner[index]
            if char == "\\":
                if index + 1 >= len(inner):
                    raise MetadataError("Ungültige Escape-Sequenz im DEFINER")
                chars.append(inner[index + 1])
                index += 2
                continue
            if char == quote:
                if index + 1 < len(inner) and inner[index + 1] == quote:
                    chars.append(quote)
                    index += 2
                    continue
                raise MetadataError("Ungültiges Quote im DEFINER-Account")
            chars.append(char)
            index += 1
        decoded = "".join(chars)
    if not decoded or any(ord(char) < 32 or ord(char) == 127 for char in decoded):
        raise MetadataError("Ungültiger DEFINER-Account")
    return decoded


def parse_definer_account(value: str) -> tuple[str, str]:
    user, host = _split_account(value)
    return _parse_account_part(user), _parse_account_part(host)


def parse_inventory(kind: str, output: str) -> tuple:
    """Parst HEX-kodierte Namen und optional DEFINER-Konten."""

    values: list = []
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if kind in {"triggers", "events"}:
            values.append(_decode_hex(line))
        elif kind == "routines":
            routine_type, separator, encoded_name = line.partition(":")
            routine_type = routine_type.upper()
            if not separator or routine_type not in {"PROCEDURE", "FUNCTION"}:
                raise MetadataError("Ungültige Routineninventur")
            values.append((routine_type, _decode_hex(encoded_name)))
        elif kind == "definers":
            columns = line.split("\t")
            if len(columns) != 3:
                raise MetadataError("Ungültige DEFINER-Inventur")
            object_type = columns[0].upper()
            if object_type not in {"PROCEDURE", "FUNCTION", "TRIGGER", "EVENT"}:
                raise MetadataError("Unbekannter DEFINER-Objekttyp")
            user, host = parse_definer_account(_decode_hex(columns[2]))
            values.append(
                DefinerRecord(object_type, _decode_hex(columns[1]), user, host)
            )
        else:
            raise MetadataError(f"Unbekannte Inventurart: {kind}")
    if len(values) != len(set(values)):
        raise MetadataError(f"Doppelte Objekte in der {kind}-Inventur")
    if kind == "definers":
        keys = [(value.object_type, value.object_name) for value in values]
        if len(keys) != len(set(keys)):
            raise MetadataError("Konfliktierende DEFINER-Objekte in der Inventur")
        return tuple(
            sorted(
                values,
                key=lambda value: (
                    value.object_type,
                    value.object_name,
                    value.user,
                    value.host,
                ),
            )
        )
    return tuple(sorted(values))


def inventory_queries(db_name: str) -> dict[str, str]:
    """Liefert Inventurabfragen; db_name wurde zuvor streng validiert."""

    literal = db_name.replace("\\", "\\\\").replace("'", "''")
    return {
        "triggers": (
            "SELECT HEX(TRIGGER_NAME) FROM information_schema.TRIGGERS "
            f"WHERE TRIGGER_SCHEMA = '{literal}' ORDER BY TRIGGER_NAME"
        ),
        "routines": (
            "SELECT CONCAT(ROUTINE_TYPE, ':', HEX(ROUTINE_NAME)) "
            "FROM information_schema.ROUTINES "
            f"WHERE ROUTINE_SCHEMA = '{literal}' "
            "ORDER BY ROUTINE_TYPE, ROUTINE_NAME"
        ),
        "events": (
            "SELECT HEX(EVENT_NAME) FROM information_schema.EVENTS "
            f"WHERE EVENT_SCHEMA = '{literal}' ORDER BY EVENT_NAME"
        ),
        "definers": (
            "SELECT 'PROCEDURE', HEX(ROUTINE_NAME), HEX(DEFINER) "
            "FROM information_schema.ROUTINES "
            f"WHERE ROUTINE_SCHEMA = '{literal}' AND ROUTINE_TYPE = 'PROCEDURE' "
            "UNION ALL SELECT 'FUNCTION', HEX(ROUTINE_NAME), HEX(DEFINER) "
            "FROM information_schema.ROUTINES "
            f"WHERE ROUTINE_SCHEMA = '{literal}' AND ROUTINE_TYPE = 'FUNCTION' "
            "UNION ALL SELECT 'TRIGGER', HEX(TRIGGER_NAME), HEX(DEFINER) "
            "FROM information_schema.TRIGGERS "
            f"WHERE TRIGGER_SCHEMA = '{literal}' "
            "UNION ALL SELECT 'EVENT', HEX(EVENT_NAME), HEX(DEFINER) "
            "FROM information_schema.EVENTS "
            f"WHERE EVENT_SCHEMA = '{literal}' "
            "ORDER BY 1, 2"
        ),
    }


def _grantee_user(value: str) -> str:
    """Extrahiert den Benutzernamen aus ``user@host`` ohne Host zu bewerten."""

    candidate = value.strip()
    if candidate.startswith("`"):
        match = re.match(r"`((?:``|[^`])+)`", candidate)
        if match:
            return match.group(1).replace("``", "`")
    if candidate.startswith("'"):
        end = candidate.find("'", 1)
        if end > 1:
            return candidate[1:end]
    if candidate.startswith('"'):
        end = candidate.find('"', 1)
        if end > 1:
            return candidate[1:end]
    return candidate.split("@", 1)[0].strip().strip("'\"")


def validate_current_user(output: str, expected_user: str) -> None:
    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != 1 or _grantee_user(lines[0]) != expected_user:
        raise MetadataError("CNF-Benutzer stimmt nicht mit der Konfiguration überein")


def validate_no_active_role(output: str) -> None:
    """Verlangt das Ergebnis von ``SELECT CURRENT_ROLE() IS NULL``."""

    lines = [line.strip() for line in output.splitlines() if line.strip()]
    if len(lines) != 1 or lines[0] != "1":
        raise MetadataError("Aktive Datenbankrollen sind nicht erlaubt")


def _grant_parts(line: str) -> tuple[set[str], str, str] | None:
    raw = line.strip()
    if re.search(r"\bWITH\s+GRANT\s+OPTION\b", raw, re.IGNORECASE):
        raise MetadataError("WITH GRANT OPTION ist nicht erlaubt")
    match = re.match(r"^GRANT\s+(.+?)\s+ON\s+(.+?)\s+TO\s+(.+)$", raw, re.IGNORECASE)
    if not match:
        return None
    privileges_text, target, grantee_with_suffix = match.groups()
    grantee = re.split(r"\s+WITH\s+", grantee_with_suffix, maxsplit=1, flags=re.IGNORECASE)[0].strip()
    privileges = {item.strip().upper() for item in privileges_text.split(",") if item.strip()}
    return privileges, target.strip().replace("`", ""), grantee


def _target_matches(target: str, db_name: str) -> bool:
    normalized = target.strip().replace("'", "").upper()
    return normalized in {db_name.upper(), f"{db_name.upper()}.*"}


def _validate_grants(
    output: str,
    db_name: str,
    *,
    required: set[str],
    allowed: set[str],
    expected_user: str | None = None,
) -> None:
    seen_target: set[str] = set()
    for raw_line in output.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        parts = _grant_parts(line)
        if parts is None:
            raise MetadataError(
                "Nicht auswertbare oder rollenbasierte Grants sind nicht erlaubt"
            )
        privileges, target, grantee = parts
        if expected_user is not None and _grantee_user(grantee) != expected_user:
            raise MetadataError("SHOW GRANTS gehoert nicht zum konfigurierten Benutzer")
        if "ALL PRIVILEGES" in privileges or "GRANT OPTION" in privileges:
            raise MetadataError("Zu breite Datenbankrechte (ALL/GRANT OPTION)")
        unknown = privileges - allowed - {"USAGE"}
        if unknown:
            raise MetadataError("Nicht freigegebene Zusatzrechte am Datenbankbenutzer")
        target_upper = target.upper()
        target_match = _target_matches(target, db_name)
        if target_upper == "*.*":
            if privileges - {"USAGE"}:
                raise MetadataError("Globale Rechte sind über USAGE hinaus nicht erlaubt")
        elif target_match:
            seen_target.update(privileges)
        elif privileges - {"USAGE"}:
            raise MetadataError("Rechte auf eine fremde Datenbank sind nicht erlaubt")
    missing = required - seen_target
    if missing:
        raise MetadataError(
            "Fehlende Datenbankrechte: " + ", ".join(sorted(missing))
        )


def validate_data_grants(output: str, db_name: str, expected_user: str | None = None) -> None:
    """Der Datenbenutzer bleibt auf Lesen von Tabellen/Views beschränkt."""

    _validate_grants(
        output,
        db_name,
        required={"SELECT", "SHOW VIEW"},
        allowed={"SELECT", "SHOW VIEW"},
        expected_user=expected_user,
    )


@dataclass(frozen=True)
class _SqlToken:
    kind: str
    value: str


def _word_is(token: _SqlToken, word: str) -> bool:
    return token.kind == "word" and token.value.upper() == word


def _quoted_end(sql: str, start: int, quote: str) -> int:
    index = start + 1
    while index < len(sql):
        if sql[index] == "\\":
            index += 2
            continue
        if sql[index] == quote:
            if index + 1 < len(sql) and sql[index + 1] == quote:
                index += 2
                continue
            return index + 1
        index += 1
    raise MetadataError("Nicht abgeschlossener SQL-String oder Identifier")


def _lex_sql(sql: str, *, allow_directives: bool = True) -> list[_SqlToken]:
    """Lexikt SQL so, dass Strings/Kommentare keine scheinbaren DDL-Objekte erzeugen."""

    tokens: list[_SqlToken] = []
    index = 0
    line_start = True
    while index < len(sql):
        if allow_directives and line_start:
            directive = re.match(
                r"[ \t]*DELIMITER[ \t]+([^ \t\r\n]+)[ \t]*(?:\r\n|\r|\n|$)",
                sql[index:],
                re.IGNORECASE,
            )
            if directive:
                tokens.append(_SqlToken("delimiter", directive.group(1)))
                index += directive.end()
                line_start = True
                continue
        char = sql[index]
        if char in " \t\r\n":
            line_start = char in "\r\n" or (line_start and char in " \t")
            index += 1
            continue
        line_start = False
        if sql.startswith("--", index) and (
            index + 2 == len(sql) or sql[index + 2].isspace()
        ):
            end = index + 2
            while end < len(sql) and sql[end] not in "\r\n":
                end += 1
            index = end
            continue
        if char == "#":
            end = index + 1
            while end < len(sql) and sql[end] not in "\r\n":
                end += 1
            index = end
            continue
        if sql.startswith("/*", index):
            end = sql.find("*/", index + 2)
            if end < 0:
                raise MetadataError("Nicht abgeschlossener SQL-Kommentar")
            versioned = sql.startswith("/*!", index)
            content_start = index + (3 if versioned else 2)
            content = sql[content_start:end]
            if versioned:
                content = re.sub(r"^\s*\d{5,6}\s*", "", content, count=1)
                # MariaDBs Sandbox-Direktive ist Client-Metainformation, kein DDL.
                if content.lstrip().startswith(chr(92) + "-"):
                    index = end + 2
                    continue
                tokens.extend(_lex_sql(content, allow_directives=False))
            index = end + 2
            continue
        if char in "'\"`":
            end = _quoted_end(sql, index, char)
            raw = sql[index + 1 : end - 1]
            if char == "`":
                tokens.append(_SqlToken("identifier", raw.replace("``", "`")))
            elif char == '"':
                tokens.append(_SqlToken("identifier", raw.replace('""', '"')))
            else:
                tokens.append(_SqlToken("string", raw))
            index = end
            continue
        if char.isalpha() or char == "_":
            end = index + 1
            while end < len(sql) and (sql[end].isalnum() or sql[end] in "_$"):
                end += 1
            tokens.append(_SqlToken("word", sql[index:end]))
            index = end
            continue
        tokens.append(_SqlToken("symbol", char))
        index += 1
    return tokens


def _delimiter_size(tokens: list[_SqlToken], index: int, delimiter: str) -> int:
    if not delimiter or index + len(delimiter) > len(tokens):
        return 0
    for offset, char in enumerate(delimiter):
        token = tokens[index + offset]
        if token.kind != "symbol" or token.value != char:
            return 0
    return len(delimiter)


def _previous_word(statement: list[_SqlToken]) -> str:
    for token in reversed(statement[:-1]):
        if token.kind == "word":
            return token.value.upper()
    return ""


def _update_routine_blocks(
    statement: list[_SqlToken],
    tokens: list[_SqlToken],
    index: int,
    blocks: list[str],
) -> bool:
    """Pflegt BEGIN/IF/CASE/... und meldet, ob das nächste Wort zu END gehört."""

    token = statement[-1]
    word = token.value.upper()
    previous = _previous_word(statement)
    next_token = tokens[index + 1] if index + 1 < len(tokens) else None
    next_word = next_token.value.upper() if next_token and next_token.kind == "word" else ""
    if word == "BEGIN":
        blocks.append("BEGIN")
    elif word in {"IF", "CASE", "LOOP", "REPEAT", "WHILE", "FOR"}:
        if previous == "END":
            return False
        if word == "IF" and next_token and next_token.value == "(":
            return False
        if word == "LOOP" and previous in {"FOR", "WHILE"}:
            return False
        if word == "FOR" and next_word in {"UPDATE", "EACH"}:
            return False
        blocks.append(word)
    elif word == "END":
        if next_word in {"IF", "CASE", "LOOP", "REPEAT", "WHILE", "FOR"}:
            if not blocks or blocks[-1] != next_word:
                raise MetadataError("Unausgeglichener Routine-Block in DDL")
            blocks.pop()
            return True
        if not blocks:
            raise MetadataError("Unausgeglichener Routine-Block in DDL")
        if blocks[-1] == "CASE":
            # CASE-Expression: END; CASE-Anweisung: END CASE.
            blocks.pop()
            return False
        if blocks[-1] != "BEGIN":
            raise MetadataError("Unausgeglichener Routine-Block in DDL")
        blocks.pop()
    return False


def _split_sql_statements(tokens: list[_SqlToken]) -> list[list[_SqlToken]]:
    statements: list[list[_SqlToken]] = []
    current: list[_SqlToken] = []
    blocks: list[str] = []
    compound = False
    delimiter = ";"
    index = 0
    while index < len(tokens):
        token = tokens[index]
        if token.kind == "delimiter":
            if current:
                if blocks:
                    raise MetadataError("DELIMITER innerhalb eines Routine-Blocks")
                statements.append(current)
                current = []
            delimiter = token.value
            compound = False
            index += 1
            continue
        delimiter_size = _delimiter_size(tokens, index, delimiter)
        if delimiter_size and not blocks:
            if current:
                statements.append(current)
                current = []
            compound = False
            index += delimiter_size
            continue
        current.append(token)
        consume_next = False
        if token.kind == "word":
            if not compound:
                words = [item for item in current if item.kind == "word"]
                compound = bool(
                    words
                    and _word_is(words[0], "CREATE")
                    and any(
                        _word_is(item, object_type)
                        for item in words[1:]
                        for object_type in ("PROCEDURE", "FUNCTION", "TRIGGER", "EVENT")
                    )
                )
            if compound:
                consume_next = _update_routine_blocks(current, tokens, index, blocks)
        index += 1
        if consume_next and index < len(tokens):
            current.append(tokens[index])
            index += 1
    if blocks:
        raise MetadataError("Nicht abgeschlossener Routine-Block in DDL")
    if current:
        statements.append(current)
    return statements


def _object_name(statement: list[_SqlToken], index: int) -> str | None:
    if index >= len(statement) or statement[index].kind not in {"word", "identifier"}:
        return None
    name = statement[index].value
    if (
        index + 2 < len(statement)
        and statement[index + 1].value == "."
        and statement[index + 2].kind in {"word", "identifier"}
    ):
        name = statement[index + 2].value
    return name


def _account_token(token: _SqlToken) -> str:
    if token.kind not in {"word", "identifier", "string"}:
        raise MetadataError("Ungültiger DEFINER-Account in DDL")
    value = token.value
    if token.kind == "word" and any(
        char.isspace() or char in {"`", "'", '"', "\\", "@"} for char in value
    ):
        raise MetadataError("Ungültiger unquotierter DEFINER-Account in DDL")
    chars: list[str] = []
    index = 0
    while index < len(value):
        char = value[index]
        if char == "\\":
            if index + 1 >= len(value):
                raise MetadataError("Ungültige Escape-Sequenz im DEFINER")
            chars.append(value[index + 1])
            index += 2
            continue
        if token.kind == "string" and char in {"`", "'", '"'}:
            if index + 1 < len(value) and value[index + 1] == char:
                chars.append(char)
                index += 2
                continue
        chars.append(char)
        index += 1
    decoded = "".join(chars)
    if not decoded or any(ord(char) < 32 or ord(char) == 127 for char in decoded):
        raise MetadataError("Ungültiger DEFINER-Account in DDL")
    return decoded


def _statement_header(
    statement: list[_SqlToken],
) -> tuple[str, str, str | None, tuple[str, str] | None] | None:
    if not statement or statement[0].kind != "word":
        return None
    action = statement[0].value.upper()
    if action not in {"CREATE", "DROP", "ALTER", "RENAME"}:
        return None
    index = 1
    if action in {"ALTER", "RENAME", "DROP"}:
        if index < len(statement) and _word_is(statement[index], "TABLE"):
            return action, "TABLE", None, None
        if action == "DROP" and index < len(statement) and statement[index].kind == "word":
            return action, statement[index].value.upper(), None, None
        return action, "", None, None
    if index + 1 < len(statement) and _word_is(statement[index], "OR") and _word_is(statement[index + 1], "REPLACE"):
        index += 2
    definer: tuple[str, str] | None = None
    if index < len(statement) and _word_is(statement[index], "DEFINER"):
        index += 1
        if index < len(statement) and statement[index].value == "=":
            index += 1
        if index + 2 >= len(statement) or statement[index + 1].value != "@":
            raise MetadataError("Ungültiger DEFINER in DDL")
        definer = (
            _account_token(statement[index]),
            _account_token(statement[index + 2]),
        )
        index += 3
    if index < len(statement) and _word_is(statement[index], "AGGREGATE"):
        index += 1
    if index >= len(statement) or statement[index].kind != "word":
        return action, "", None, definer
    object_type = statement[index].value.upper()
    return action, object_type, _object_name(statement, index + 1), definer


def _validate_definer_records(
    inventory: MetadataInventory,
    expected: dict[str, set[str]],
    found: dict[str, tuple[str, str] | None],
) -> None:
    if inventory.definers is None:
        return
    expected_keys = {
        (object_type, name)
        for object_type, names in expected.items()
        for name in names
    }
    inventory_keys = {
        (record.object_type, record.object_name) for record in inventory.definers
    }
    if inventory_keys != expected_keys:
        raise MetadataError("DEFINER-Inventur passt nicht zur Objektinventur")
    for record in inventory.definers:
        key = (record.object_type, record.object_name)
        if found.get(key) != (record.user, record.host):
            raise MetadataError(
                f"DEFINER für {record.object_type} nicht bestätigt"
            )


def validate_ddl_sql(sql: str, inventory: MetadataInventory) -> None:
    """Vergleicht DDL-Objekte und optional deren DEFINER mit der Inventur."""

    statements = _split_sql_statements(_lex_sql(sql))
    found: dict[str, list[str]] = {
        "TRIGGER": [],
        "PROCEDURE": [],
        "FUNCTION": [],
        "EVENT": [],
    }
    found_definers: dict[tuple[str, str], tuple[str, str] | None] = {}
    for statement in statements:
        header = _statement_header(statement)
        if header is None:
            continue
        action, object_type, name, definer = header
        if object_type == "TABLE" and action in {"CREATE", "DROP", "ALTER", "RENAME"}:
            raise MetadataError("DDL-Abschnitt enthält unerwartete Tabellen-DDL")
        if action != "CREATE" or object_type not in found:
            continue
        if name is None:
            raise MetadataError(f"DDL-Objektname für {object_type} fehlt")
        found[object_type].append(name)
        key = (object_type, name)
        if key in found_definers and found_definers[key] != definer:
            raise MetadataError("Konfliktierende DEFINER in DDL")
        found_definers[key] = definer
    expected = {
        "TRIGGER": set(inventory.triggers),
        "PROCEDURE": {name for kind, name in inventory.routines if kind == "PROCEDURE"},
        "FUNCTION": {name for kind, name in inventory.routines if kind == "FUNCTION"},
        "EVENT": set(inventory.events),
    }
    for object_type, expected_names in expected.items():
        names = found[object_type]
        if len(names) != len(expected_names) or set(names) != expected_names:
            raise MetadataError(
                f"DDL-Vollständigkeit für {object_type} nicht bestätigt "
                f"(erwartet {len(expected_names)}, gefunden {len(names)})"
            )
    _validate_definer_records(inventory, expected, found_definers)


def target_account_query() -> str:
    return "SELECT HEX(User), HEX(Host) FROM mysql.user ORDER BY User, Host"


def parse_target_accounts(output: str) -> tuple[tuple[str, str], ...]:
    accounts: list[tuple[str, str]] = []
    for raw_line in output.splitlines():
        line = raw_line.strip(" \r\n")
        if not line:
            continue
        columns = line.split("\t")
        if len(columns) != 2:
            raise MetadataError("Ungültige Zielkonto-Inventur")
        accounts.append(
            (
                _decode_hex(columns[0], allow_empty=True),
                _decode_hex(columns[1], allow_empty=True),
            )
        )
    if len(accounts) != len(set(accounts)):
        raise MetadataError("Doppelte Zielkonten in der Inventur")
    return tuple(sorted(accounts))


def definers_manifest(records: Collection[DefinerRecord]) -> list[dict[str, str]]:
    serialized: list[dict[str, str]] = []
    for record in sorted(
        records,
        key=lambda value: (
            value.object_type,
            value.object_name,
            value.user,
            value.host,
        ),
    ):
        if record.object_type not in {"PROCEDURE", "FUNCTION", "TRIGGER", "EVENT"}:
            raise MetadataError("Unbekannter DEFINER-Objekttyp")
        if any(
            not isinstance(value, str)
            or not value
            or any(ord(char) < 32 or ord(char) == 127 for char in value)
            for value in (record.object_name, record.user, record.host)
        ):
            raise MetadataError("Ungültiger DEFINER-Eintrag")
        serialized.append(
            {
                "object_type": record.object_type,
                "object_name": record.object_name,
                "user": record.user,
                "host": record.host,
            }
        )
    return serialized


def _manifest_definers(manifest: Mapping[str, Any]) -> tuple[DefinerRecord, ...] | None:
    if "definers" not in manifest:
        return None
    raw = manifest["definers"]
    if not isinstance(raw, list):
        raise MetadataError("DEFINER-Manifest ist keine Liste")
    records: list[DefinerRecord] = []
    for item in raw:
        if not isinstance(item, dict) or any(
            key not in item for key in ("object_type", "object_name", "user", "host")
        ):
            raise MetadataError("Ungültiger DEFINER-Manifest-Eintrag")
        record = DefinerRecord(
            item["object_type"],
            item["object_name"],
            item["user"],
            item["host"],
        )
        definers_manifest((record,))
        records.append(record)
    keys = [(record.object_type, record.object_name) for record in records]
    if len(keys) != len(set(keys)):
        raise MetadataError("Doppelte DEFINER-Objekte im Manifest")
    return tuple(records)


def build_restore_prerequisite_report(
    manifest: Mapping[str, Any],
    target_accounts: Collection[tuple[str, str]] | None,
) -> dict[str, Any]:
    unknown = {
        "status": "unknown",
        "missing": [],
        "action": "DEFINER-Metadaten oder Zielkonten nicht verlässlich lesbar; vor dem Import stoppen.",
    }
    if not isinstance(manifest, Mapping) or target_accounts is None:
        return unknown
    try:
        records = _manifest_definers(manifest)
        if records is None:
            return unknown
        targets: set[tuple[str, str]] = set()
        for account in target_accounts:
            if (
                not isinstance(account, (tuple, list))
                or len(account) != 2
                or not all(isinstance(value, str) for value in account)
            ):
                return unknown
            targets.add((account[0], account[1]))
    except (MetadataError, TypeError, ValueError):
        return unknown
    if not records:
        return {
            "status": "no-scoped-definers",
            "missing": [],
            "action": "Keine DEFINER in Prozeduren, Funktionen, Triggern oder Events; Views sind nicht auditiert.",
        }
    grouped: dict[tuple[str, str], list[dict[str, str]]] = {}
    for record in records:
        account = (record.user, record.host)
        if account not in targets:
            grouped.setdefault(account, []).append(
                {
                    "object_type": record.object_type,
                    "object_name": record.object_name,
                }
            )
    if grouped:
        missing = [
            {
                "user": user,
                "host": host,
                "objects": sorted(
                    objects,
                    key=lambda value: (value["object_type"], value["object_name"]),
                ),
            }
            for (user, host), objects in sorted(grouped.items())
        ]
        return {
            "status": "blocked",
            "missing": missing,
            "action": "Exakte Konten über den freigegebenen Secret-Prozess bereitstellen und Rechte gesondert ableiten; danach Preflight wiederholen.",
        }
    return {
        "status": "accounts-present",
        "missing": [],
        "action": "Konten vorhanden; Rechte und funktionale Ausführung sind weiterhin gesondert zu prüfen.",
    }
