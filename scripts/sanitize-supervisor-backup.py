#!/usr/bin/env python3
"""Bereinigt einen Ingress-Token in einem einzelnen unverschlüsselten App-Backup."""

from __future__ import annotations

import argparse
import copy
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import re
import secrets
import stat
import sys
import tarfile
import tempfile
from dataclasses import dataclass
from typing import Any, Callable

_MAX_JSON_BYTES = 1024 * 1024
_BACKUP_SLUG = re.compile(r"^[0-9a-f]{8}$")
_APP_SLUG = re.compile(r"^[A-Za-z0-9_-]+$")


class SanitizeError(ValueError):
    """Das Archiv erfüllt die engen Migrationsbedingungen nicht."""


@dataclass(frozen=True)
class SourceArchive:
    backup_member: str
    app_member: str
    addon_member: str
    backup_data: bytes
    addon_data: bytes
    new_backup_slug: str
    app_slug: str
    access_token_removed: bool


def _normalized_name(name: str) -> str:
    normalized = name.rstrip("/")
    while normalized.startswith("./"):
        normalized = normalized[2:]
    if normalized in {"", "."}:
        return "."
    if (
        normalized.startswith("/")
        or "\x00" in normalized
        or any(part in {"", ".", ".."} for part in normalized.split("/"))
    ):
        raise SanitizeError("Ungültiger Archivpfad")
    return normalized


def _member_map(members: list[tarfile.TarInfo]) -> dict[str, tarfile.TarInfo]:
    result: dict[str, tarfile.TarInfo] = {}
    for member in members:
        normalized = _normalized_name(member.name)
        if normalized in result:
            raise SanitizeError("Doppelter Archivpfad")
        if not (member.isfile() or member.isdir()):
            raise SanitizeError("Nicht regulärer Archiv-Eintrag")
        if normalized == "." and not member.isdir():
            raise SanitizeError("Ungültiger Archivpfad")
        result[normalized] = member
    return result


def _read_json(fileobj: Any, description: str) -> dict[str, Any]:
    if fileobj is None:
        raise SanitizeError(f"{description} fehlt")
    data = fileobj.read(_MAX_JSON_BYTES + 1)
    if len(data) > _MAX_JSON_BYTES:
        raise SanitizeError(f"{description} ist zu groß")
    try:
        value = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SanitizeError(f"{description} ist ungültig") from error
    if not isinstance(value, dict):
        raise SanitizeError(f"{description} ist kein JSON-Objekt")
    return value


def _json_bytes(value: dict[str, Any]) -> bytes:
    return json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    ).encode("utf-8")


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _fsync_directory(path: Path) -> None:
    descriptor = os.open(path, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _check_source_file(source: Path) -> None:
    info = source.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise SanitizeError("Quelle ist keine reguläre Datei")
    if info.st_uid not in {0, os.geteuid()}:
        raise SanitizeError("Quelle gehört nicht root oder dem laufenden Benutzer")
    if stat.S_IMODE(info.st_mode) & 0o077:
        raise SanitizeError("Quelle muss den Modus 0600 oder restriktiver haben")


def _check_output_parent(parent: Path) -> None:
    info = parent.stat()
    if not stat.S_ISDIR(info.st_mode):
        raise SanitizeError("Ausgabeverzeichnis ist kein Verzeichnis")
    if info.st_uid not in {0, os.geteuid()}:
        raise SanitizeError("Ausgabeverzeichnis gehört nicht root oder dem laufenden Benutzer")
    if stat.S_IMODE(info.st_mode) & 0o022:
        raise SanitizeError("Ausgabeverzeichnis ist für Gruppe/andere schreibbar")


def _inspect_source(
    source: Path,
    app_slug: str,
    slug_factory: Callable[[], str],
    *,
    remove_access_token: bool = False,
) -> SourceArchive:
    if not _APP_SLUG.fullmatch(app_slug):
        raise SanitizeError("Ungültiger App-Slug")
    with tarfile.open(source, mode="r:") as outer:
        outer_members = _member_map(outer.getmembers())
        if set(outer_members) != {"backup.json", f"{app_slug}.tar.gz"}:
            raise SanitizeError("Erwartet werden genau backup.json und ein App-Archiv")
        backup_member = outer_members["backup.json"]
        app_member = outer_members[f"{app_slug}.tar.gz"]
        if not backup_member.isfile() or not app_member.isfile():
            raise SanitizeError("Backup-Metadaten oder App-Archiv sind nicht regulär")
        backup = _read_json(outer.extractfile(backup_member), "backup.json")
        addons = backup.get("addons")
        single_app = addons == [app_slug] or (
            isinstance(addons, list)
            and len(addons) == 1
            and isinstance(addons[0], dict)
            and addons[0].get("slug") == app_slug
        )
        homeassistant = backup.get("homeassistant")
        if (
            backup.get("type") != "partial"
            or backup.get("protected") is not False
            or (homeassistant is not False and homeassistant is not None)
            or backup.get("folders") != []
            or not single_app
        ):
            raise SanitizeError("Nur ein unverschlüsseltes Teil-Backup genau einer App ist erlaubt")
        old_slug = backup.get("slug")
        if not isinstance(old_slug, str) or not _BACKUP_SLUG.fullmatch(old_slug):
            raise SanitizeError("Ungültige bisherige Backup-ID")
        new_slug = slug_factory()
        if not isinstance(new_slug, str) or not _BACKUP_SLUG.fullmatch(new_slug):
            raise SanitizeError("Ungültige neue Backup-ID")
        if new_slug == old_slug:
            raise SanitizeError("Die neue Backup-ID muss sich unterscheiden")

        app_file = outer.extractfile(app_member)
        if app_file is None:
            raise SanitizeError("App-Archiv fehlt")
        with tarfile.open(fileobj=app_file, mode="r:gz") as inner:
            inner_members = _member_map(inner.getmembers())
            addon_matches = [
                member for name, member in inner_members.items() if name == "addon.json"
            ]
            if len(addon_matches) != 1 or not addon_matches[0].isfile():
                raise SanitizeError("Genau ein reguläres addon.json wird erwartet")
            addon_member = addon_matches[0]
            addon = _read_json(inner.extractfile(addon_member), "addon.json")

    system = addon.get("system")
    user = addon.get("user")
    if not isinstance(system, dict) or not isinstance(user, dict):
        raise SanitizeError("addon.json benötigt system- und user-Objekte")
    system_slug = system.get("slug")
    local_store_slug = app_slug.removeprefix("local_") if app_slug.startswith("local_") else None
    if system_slug != app_slug and system_slug != local_store_slug:
        raise SanitizeError("App-Slug stimmt nicht überein")
    if system.get("ingress") is not False:
        raise SanitizeError("Die Migration ist nur bei ingress: false erlaubt")
    if system.get("hassio_api") is not False:
        raise SanitizeError("Die Migration ist nur ohne Supervisor-API erlaubt")
    if "access_token" in user and not remove_access_token:
        raise SanitizeError("Ein vorhandener access_token muss gesondert behandelt werden")
    if not isinstance(user.get("ingress_token"), str):
        raise SanitizeError("ingress_token fehlt oder hat einen ungültigen Typ")
    if not isinstance(user.get("options"), dict):
        raise SanitizeError("Benutzeroptionen fehlen")

    changed_backup = copy.deepcopy(backup)
    changed_backup["slug"] = new_slug
    changed_addon = copy.deepcopy(addon)
    changed_addon["user"]["ingress_token"] = ""
    access_token_removed = remove_access_token and "access_token" in user
    if access_token_removed:
        del changed_addon["user"]["access_token"]
    addon_name = addon_member.name
    return SourceArchive(
        backup_member=backup_member.name,
        app_member=app_member.name,
        addon_member=addon_name,
        backup_data=_json_bytes(changed_backup),
        addon_data=_json_bytes(changed_addon),
        new_backup_slug=new_slug,
        app_slug=app_slug,
        access_token_removed=access_token_removed,
    )


def _rewrite_inner(source: Path, info: SourceArchive, target: Path) -> None:
    with tarfile.open(source, mode="r:") as outer:
        app_file = outer.extractfile(info.app_member)
        if app_file is None:
            raise SanitizeError("App-Archiv fehlt")
        with tarfile.open(fileobj=app_file, mode="r|gz") as inner_source:
            descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, "wb") as raw:
                with gzip.GzipFile(fileobj=raw, mode="wb", compresslevel=6, mtime=0) as zipped:
                    with tarfile.open(fileobj=zipped, mode="w|") as inner_target:
                        for member in inner_source:
                            normalized = _normalized_name(member.name)
                            replacement = normalized == "addon.json"
                            output_member = copy.copy(member)
                            if replacement:
                                output_member.size = len(info.addon_data)
                                fileobj: Any = io.BytesIO(info.addon_data)
                            elif member.isfile():
                                fileobj = inner_source.extractfile(member)
                            else:
                                fileobj = None
                            inner_target.addfile(output_member, fileobj)


def _rewrite_outer(source: Path, info: SourceArchive, inner: Path, target: Path) -> None:
    with tarfile.open(source, mode="r|") as outer_source:
        descriptor = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, "wb") as raw:
            with tarfile.open(fileobj=raw, mode="w|") as outer_target:
                with inner.open("rb") as inner_file:
                    for member in outer_source:
                        normalized = _normalized_name(member.name)
                        output_member = copy.copy(member)
                        if normalized == "backup.json":
                            output_member.size = len(info.backup_data)
                            fileobj: Any = io.BytesIO(info.backup_data)
                        elif normalized == f"{info.app_slug}.tar.gz":
                            output_member.size = inner.stat().st_size
                            fileobj = inner_file
                        else:
                            raise SanitizeError("Unerwarteter äußerer Archiv-Eintrag")
                        outer_target.addfile(output_member, fileobj)
            raw.flush()
            os.fsync(raw.fileno())


def sanitize_backup(
    source: Path,
    output: Path,
    app_slug: str,
    *,
    slug_factory: Callable[[], str] = lambda: secrets.token_hex(4),
    remove_access_token: bool = False,
) -> dict[str, Any]:
    source = Path(source)
    output = Path(output)
    _check_source_file(source)
    _check_output_parent(output.parent)
    if output.exists() or output.is_symlink():
        raise SanitizeError("Ausgabedatei existiert bereits")
    if source.absolute() == output.absolute():
        raise SanitizeError("Quelle und Ausgabe müssen verschieden sein")
    info = _inspect_source(
        source, app_slug, slug_factory, remove_access_token=remove_access_token
    )
    source_hash = _sha256(source)
    with tempfile.TemporaryDirectory(prefix=".sanitize-", dir=output.parent) as temporary:
        temp = Path(temporary)
        inner = temp / "app.tar.gz"
        rewritten = temp / "backup.tar"
        _rewrite_inner(source, info, inner)
        _rewrite_outer(source, info, inner, rewritten)
        try:
            os.link(rewritten, output)
        except FileExistsError as error:
            raise SanitizeError("Ausgabedatei existiert bereits") from error
        _fsync_directory(output.parent)
    if _sha256(source) != source_hash:
        raise SanitizeError("Quelle wurde während der Verarbeitung verändert")
    return {
        "app_slug": info.app_slug,
        "backup_slug": info.new_backup_slug,
        "ingress_token_empty": True,
        "access_token_absent": True,
        "access_token_removed": info.access_token_removed,
        "options_unchanged": True,
        "output": str(output),
        "output_mode": oct(stat.S_IMODE(output.stat().st_mode)),
        "sha256": _sha256(output),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--app-slug", required=True)
    parser.add_argument("--remove-access-token", action="store_true")
    arguments = parser.parse_args(argv)
    try:
        result = sanitize_backup(
            arguments.source,
            arguments.output,
            arguments.app_slug,
            remove_access_token=arguments.remove_access_token,
        )
    except SanitizeError as error:
        print(f"FEHLER: {error}", file=sys.stderr)
        return 1
    except (OSError, tarfile.TarError) as error:
        print(f"FEHLER: Dateizugriff fehlgeschlagen ({type(error).__name__})", file=sys.stderr)
        return 1
    print(json.dumps(result, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
