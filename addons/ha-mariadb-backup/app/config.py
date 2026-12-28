"""Konfiguration laden und validieren, ohne Secrets auszugeben."""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any, Mapping
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from .secretfiles import (
    SecretFileError,
    inspect_secret_parent,
    read_secret_file,
)


class ConfigError(ValueError):
    """Die Konfiguration ist unvollständig oder ungültig."""


DEFAULT_OPTIONS: dict[str, Any] = {
    "db_host": "core-mariadb",
    "db_port": 3306,
    "db_name": "homeassistant",
    "db_user": "ha_backup",
    "db_password_file": "/share/ha-mariadb-backup/secrets/data.password",
    "schedule": "04:00",
    "timezone": "Europe/Berlin",
    "target_dir": "/share/mariadb-backup",
    "retention_days": 14,
    "gzip_level": 6,
    "dump_timeout_seconds": 3600,
    "retry_attempts": 3,
    "retry_backoff_seconds": 300,
    "run_on_start": False,
}

_SCHEDULE_RE = re.compile(r"^([01]\d|2[0-3]):[0-5]\d$")
_DB_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,64}$")


@dataclass(frozen=True)
class AppConfig:
    db_host: str = "core-mariadb"
    db_port: int = 3306
    db_name: str = "homeassistant"
    db_user: str = "ha_backup"
    db_password: str = field(default="", repr=False)
    schedule: str = "04:00"
    timezone: str = "Europe/Berlin"
    target_dir: Path = Path("/share/mariadb-backup")
    retention_days: int = 14
    gzip_level: int = 6
    dump_timeout_seconds: int = 3600
    retry_attempts: int = 3
    retry_backoff_seconds: int = 300
    run_on_start: bool = False
    dump_binary: str = "mariadb-dump"
    db_password_file: Path = Path("/share/ha-mariadb-backup/secrets/data.password")
    mariadb_binary: str = "mariadb"
    # Von validate_config retainierte Identitäten; keine Nutzeroptionen.
    target_root: Path | None = field(default=None, repr=False)
    target_root_device: int | None = field(default=None, repr=False)
    target_root_inode: int | None = field(default=None, repr=False)
    target_relative: Path = field(default=Path("."), repr=False)
    db_password_parent_device: int | None = field(default=None, repr=False)
    db_password_parent_inode: int | None = field(default=None, repr=False)
    db_password_root: tuple[Path, int, int] | None = field(default=None, repr=False)

    @property
    def tz(self) -> ZoneInfo:
        return ZoneInfo(self.timezone)

    @property
    def schedule_time(self) -> tuple[int, int]:
        hour, minute = self.schedule.split(":", 1)
        return int(hour), int(minute)

    def safe_dict(self) -> dict[str, Any]:
        """Gibt eine für Logs geeignete Ansicht ohne Klartextpasswort zurück."""
        return {
            "db_host": self.db_host,
            "db_port": self.db_port,
            "db_name": self.db_name,
            "db_user": self.db_user,
            "db_password": "***" if self.db_password else "",
            "db_password_file": str(self.db_password_file),
            "schedule": self.schedule,
            "timezone": self.timezone,
            "target_dir": str(self.target_dir),
            "retention_days": self.retention_days,
            "gzip_level": self.gzip_level,
            "dump_timeout_seconds": self.dump_timeout_seconds,
            "retry_attempts": self.retry_attempts,
            "retry_backoff_seconds": self.retry_backoff_seconds,
            "run_on_start": self.run_on_start,
            "dump_binary": self.dump_binary,
            "mariadb_binary": self.mariadb_binary,
        }


def _control_free(
    value: str, name: str, *, allow_empty: bool = False, strip: bool = True
) -> str:
    if not isinstance(value, str):
        raise ConfigError(f"{name} muss eine Zeichenkette sein")
    if not allow_empty and not value:
        raise ConfigError(f"{name} darf nicht leer sein")
    if strip and value != value.strip():
        raise ConfigError(f"{name} darf keine Leerzeichen am Anfang oder Ende haben")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise ConfigError(f"{name} enthält unzulässige Steuerzeichen")
    return value


def _integer(values: Mapping[str, Any], key: str, minimum: int, maximum: int) -> int:
    value = values[key]
    if type(value) is not int or not minimum <= value <= maximum:
        raise ConfigError(f"{key} muss eine Ganzzahl zwischen {minimum} und {maximum} sein")
    return value


def _boolean(values: Mapping[str, Any], key: str) -> bool:
    value = values[key]
    if type(value) is not bool:
        raise ConfigError(f"{key} muss true oder false sein")
    return value


def _target_roots(environ: Mapping[str, str]) -> tuple[Path, ...]:
    raw = environ.get("HA_MARIADB_BACKUP_TARGET_ROOTS", "/share,/media")
    if not isinstance(raw, str):
        raise ConfigError("HA_MARIADB_BACKUP_TARGET_ROOTS muss eine Zeichenkette sein")
    try:
        roots = tuple(Path(item.strip()) for item in raw.split(",") if item.strip())
    except (TypeError, ValueError) as error:
        raise ConfigError("Ungültige Zielwurzel") from error
    if not roots:
        raise ConfigError("HA_MARIADB_BACKUP_TARGET_ROOTS darf nicht leer sein")
    return roots


def _reject_symlink_components(candidate: Path) -> None:
    current = Path(candidate.anchor)
    for component in candidate.parts[1:]:
        current = current / component
        try:
            info = os.lstat(current)
        except FileNotFoundError:
            break
        except OSError as error:
            raise ConfigError(f"Zielpfad nicht prüfbar: {current}: {error}") from error
        if stat.S_ISLNK(info.st_mode):
            raise ConfigError(f"Symlinks im Zielpfad sind nicht erlaubt: {current}")


def _validate_target(
    target_value: Any, roots: tuple[Path, ...]
) -> tuple[Path, Path, Path, os.stat_result]:
    if not isinstance(target_value, (str, Path)):
        raise ConfigError("target_dir muss ein Pfad sein")
    raw = os.fspath(target_value)
    _control_free(raw, "target_dir")
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise ConfigError("target_dir muss ein absoluter Pfad sein")
    candidate = Path(os.path.abspath(candidate))
    _reject_symlink_components(candidate)

    resolved_candidate = Path(os.path.realpath(candidate))
    for root in roots:
        if not root.is_absolute():
            raise ConfigError("Erlaubte Zielwurzeln müssen absolute Pfade sein")
        root_candidate = Path(os.path.abspath(root))
        _reject_symlink_components(root_candidate)
        try:
            relative = candidate.relative_to(root_candidate)
        except ValueError:
            continue
        resolved_root = Path(os.path.realpath(root_candidate))
        if resolved_candidate == resolved_root or relative == Path("."):
            raise ConfigError("target_dir darf nicht direkt der Zielwurzel entsprechen")
        if resolved_root in resolved_candidate.parents:
            try:
                root_info = os.stat(root_candidate, follow_symlinks=False)
            except OSError as error:
                raise ConfigError(f"Zielwurzel nicht prüfbar: {root_candidate}") from error
            if not stat.S_ISDIR(root_info.st_mode):
                raise ConfigError(f"Zielwurzel ist kein Verzeichnis: {root_candidate}")
            # realpath bleibt nur ein Validierungshinweis. SafeDirectory öffnt
            # anschließend root_candidate und jeden Bestandteil per dirfd.
            return candidate, root_candidate, relative, root_info
    raise ConfigError(
        "target_dir muss innerhalb einer erlaubten Zielwurzel liegen (Standard: /share oder /media)"
    )


def _validate_secret_path(
    value: Any, roots: tuple[Path, ...], name: str
) -> tuple[Path, Path]:
    if not isinstance(value, (str, Path)):
        raise ConfigError(f"{name} muss ein Pfad sein")
    raw = os.fspath(value)
    _control_free(raw, name)
    candidate = Path(raw)
    if not candidate.is_absolute():
        raise ConfigError(f"{name} muss ein absoluter Pfad sein")
    candidate = Path(os.path.abspath(candidate))
    for root in roots:
        if not root.is_absolute():
            raise ConfigError("Erlaubte Wurzeln müssen absolute Pfade sein")
        root_candidate = Path(os.path.abspath(root))
        try:
            relative = candidate.relative_to(root_candidate)
        except ValueError:
            continue
        if relative == Path("."):
            raise ConfigError(f"{name} darf nicht direkt der Wurzel entsprechen")
        # Symlinks und Rename-Austausch werden nicht über realpath entschieden,
        # sondern ausschließlich im folgenden dirfd-Walk geprüft.
        return candidate, root_candidate
    raise ConfigError(f"{name} muss innerhalb einer erlaubten Wurzel liegen")


def _validate_password(value: str, name: str) -> None:
    _control_free(value, name, strip=False)
    if not value.strip():
        raise ConfigError(f"{name} darf nicht nur aus Leerzeichen bestehen")
    if value.strip() in {"CHANGE_ME", "CHANGE_ME_NOW", "CHANGE_ME_DATA", "CHANGE_ME_META"}:
        raise ConfigError(f"{name} enthält noch einen Platzhalter")


def validate_config(config: AppConfig, roots: tuple[Path, ...]) -> AppConfig:
    """Validiert einen Datensatz und normalisiert den Zielpfad."""
    _control_free(config.db_host, "db_host")
    _control_free(config.db_user, "db_user")
    _control_free(config.db_name, "db_name")
    if not _DB_NAME_RE.fullmatch(config.db_name):
        raise ConfigError("db_name darf nur Buchstaben, Ziffern, _ und - enthalten (max. 64 Zeichen)")
    if config.db_password:
        _validate_password(config.db_password, "db_password")
    _control_free(config.dump_binary, "dump_binary")
    _control_free(config.mariadb_binary, "mariadb_binary")
    _control_free(config.timezone, "timezone")
    try:
        ZoneInfo(config.timezone)
    except (ZoneInfoNotFoundError, ValueError) as error:
        raise ConfigError(f"Unbekannte Zeitzone: {config.timezone}") from error
    _control_free(config.schedule, "schedule")
    if not _SCHEDULE_RE.fullmatch(config.schedule):
        raise ConfigError("schedule muss im Format HH:MM zwischen 00:00 und 23:59 liegen")

    port = _integer({"db_port": config.db_port}, "db_port", 1, 65535)
    retention = _integer({"retention_days": config.retention_days}, "retention_days", 0, 3650)
    gzip_level = _integer({"gzip_level": config.gzip_level}, "gzip_level", 1, 9)
    timeout = _integer(
        {"dump_timeout_seconds": config.dump_timeout_seconds},
        "dump_timeout_seconds",
        1,
        86400,
    )
    retry_attempts = _integer(
        {"retry_attempts": config.retry_attempts}, "retry_attempts", 1, 5
    )
    retry_backoff = _integer(
        {"retry_backoff_seconds": config.retry_backoff_seconds},
        "retry_backoff_seconds",
        0,
        3600,
    )
    run_on_start = _boolean({"run_on_start": config.run_on_start}, "run_on_start")
    target_dir, target_root, target_relative, target_root_info = _validate_target(
        config.target_dir, roots
    )
    db_password_file, db_password_root = _validate_secret_path(
        config.db_password_file, roots, "db_password_file"
    )
    try:
        data_root_info, data_parent = inspect_secret_parent(
            db_password_file, allowed_root=db_password_root
        )
    except SecretFileError as error:
        raise ConfigError(str(error)) from error

    return replace(
        config,
        db_port=port,
        retention_days=retention,
        gzip_level=gzip_level,
        dump_timeout_seconds=timeout,
        retry_attempts=retry_attempts,
        retry_backoff_seconds=retry_backoff,
        run_on_start=run_on_start,
        target_dir=target_dir,
        target_root=target_root,
        target_root_device=target_root_info.st_dev,
        target_root_inode=target_root_info.st_ino,
        target_relative=target_relative,
        db_password_file=db_password_file,
        db_password_parent_device=data_parent.st_dev,
        db_password_parent_inode=data_parent.st_ino,
        db_password_root=(
            db_password_root,
            data_root_info.st_dev,
            data_root_info.st_ino,
        ),
    )


def config_from_mapping(
    values: Mapping[str, Any],
    *,
    allowed_roots: tuple[Path, ...] | None = None,
    environ: Mapping[str, str] | None = None,
) -> AppConfig:
    """Erzeugt eine Konfiguration aus Add-on-Optionen oder einer JSON-Datei."""
    if not isinstance(values, Mapping):
        raise ConfigError("Die Konfiguration muss ein JSON-Objekt sein")
    if "db_password" in values:
        raise ConfigError(
            "db_password wird nicht mehr in App-Optionen akzeptiert; "
            "Passwort in db_password_file auslagern und den alten Schlüssel entfernen"
        )
    env = os.environ if environ is None else environ
    if env.get("HA_MARIADB_BACKUP_DB_PASSWORD") is not None:
        raise ConfigError(
            "HA_MARIADB_BACKUP_DB_PASSWORD wird nicht mehr akzeptiert; "
            "db_password_file verwenden und die alte Umgebungsvariable entfernen"
        )
    if env.get("HA_MARIADB_BACKUP_METADATA_PASSWORD_FILE") is not None:
        raise ConfigError(
            "HA_MARIADB_BACKUP_METADATA_PASSWORD_FILE wird in der Einzelkonto-Version "
            "nicht mehr akzeptiert; die Umgebungsvariable entfernen"
        )
    if "run_once" in values:
        raise ConfigError(
            "run_once wird nicht mehr als App-Option akzeptiert; "
            "Option entfernen; für einmalige lokale Tests --once verwenden"
        )
    removed = sorted(
        str(key)
        for key in set(values) & {"db_metadata_user", "db_metadata_password_file"}
    )
    if removed:
        raise ConfigError(
            "Die Einzelkonto-Version verwendet nur db_user und db_password_file; "
            "alte Optionen entfernen: " + ", ".join(removed)
        )
    unknown = sorted((str(key) for key in set(values) - set(DEFAULT_OPTIONS)))
    if unknown:
        raise ConfigError(f"Unbekannte Konfigurationsschlüssel: {', '.join(unknown)}")
    merged = dict(DEFAULT_OPTIONS)
    merged.update(values)
    if env.get("HA_MARIADB_BACKUP_DB_PASSWORD_FILE"):
        merged["db_password_file"] = env["HA_MARIADB_BACKUP_DB_PASSWORD_FILE"]
    if env.get("HA_MARIADB_BACKUP_DUMP_BINARY"):
        merged["dump_binary"] = env["HA_MARIADB_BACKUP_DUMP_BINARY"]
    if env.get("HA_MARIADB_BACKUP_MARIADB_BINARY"):
        merged["mariadb_binary"] = env["HA_MARIADB_BACKUP_MARIADB_BINARY"]

    try:
        config = AppConfig(
            db_host=merged["db_host"],
            db_port=merged["db_port"],
            db_name=merged["db_name"],
            db_user=merged["db_user"],
            schedule=merged["schedule"],
            timezone=merged["timezone"],
            target_dir=Path(merged["target_dir"]),
            retention_days=merged["retention_days"],
            gzip_level=merged["gzip_level"],
            dump_timeout_seconds=merged["dump_timeout_seconds"],
            retry_attempts=merged["retry_attempts"],
            retry_backoff_seconds=merged["retry_backoff_seconds"],
            run_on_start=merged["run_on_start"],
            dump_binary=merged.get("dump_binary", "mariadb-dump"),
            db_password_file=Path(merged["db_password_file"]),
            mariadb_binary=merged.get("mariadb_binary", "mariadb"),
        )
    except (TypeError, ValueError) as error:
        raise ConfigError(f"Ungültiger Konfigurationstyp: {error}") from error
    roots = allowed_roots if allowed_roots is not None else _target_roots(env)
    config = validate_config(config, roots)
    if (
        config.db_password_root is None
        or config.db_password_parent_device is None
        or config.db_password_parent_inode is None
    ):
        raise ConfigError("Secret-Pfad wurde nicht sicher validiert")
    data_root, data_root_device, data_root_inode = config.db_password_root
    try:
        data_password = read_secret_file(
            config.db_password_file,
            allowed_root=data_root,
            expected_root=(data_root_device, data_root_inode),
            expected_parent=(
                config.db_password_parent_device,
                config.db_password_parent_inode,
            ),
        )
    except SecretFileError as error:
        raise ConfigError(str(error)) from error
    _validate_password(data_password, "db_password")
    return replace(config, db_password=data_password)


def load_config(
    path: str | Path,
    *,
    allowed_roots: tuple[Path, ...] | None = None,
    environ: Mapping[str, str] | None = None,
) -> AppConfig:
    try:
        config_path = Path(path)
        with config_path.open(encoding="utf-8") as handle:
            values = json.load(handle)
    except FileNotFoundError as error:
        raise ConfigError(f"Konfigurationsdatei nicht gefunden: {config_path}") from error
    except json.JSONDecodeError as error:
        raise ConfigError(f"Konfigurationsdatei ist kein gültiges JSON: {error}") from error
    except (OSError, UnicodeError, TypeError, ValueError) as error:
        raise ConfigError(f"Konfigurationsdatei nicht lesbar: {error}") from error
    if not isinstance(values, dict):
        raise ConfigError("Die Konfigurationsdatei muss ein JSON-Objekt enthalten")
    return config_from_mapping(values, allowed_roots=allowed_roots, environ=environ)
