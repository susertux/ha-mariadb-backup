"""Atomare, UTF-8-kodierte Statusdatei im gesicherten Zielverzeichnis."""

from __future__ import annotations

import json
import logging
import math
import os
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .safefs import SafeDirectory, SafePathError

LOG = logging.getLogger(__name__)


@dataclass(frozen=True)
class StatusRead:
    value: dict[str, Any]
    present: bool
    usable: bool
    error: str | None = None


_STRING_FIELDS = {
    "state",
    "last_file",
    "last_path",
    "last_name",
    "last_sha256",
    "last_ddl_sha256",
    "format_version",
    "backup_scope",
    "last_started_at",
    "last_finished_at",
    "last_attempt",
    "last_success",
    "last_failure",
    "attempt_started_at",
    "attempt_finished_at",
    "updated_at",
    "target",
    "error",
    "post_publish_path",
    "recovery_file",
    "durability",
}
_INTEGER_FIELDS = {"last_size_bytes", "last_ddl_size_bytes"}
_NUMBER_FIELDS = {"duration_seconds"}
_LIST_FIELDS = {
    "warnings",
    "deleted_files",
    "retention_deleted",
    "ddl_object_counts",
    "excluded_objects",
}


def backup_identity(value: dict[str, Any]) -> str | None:
    """Liefert nur einen konsistenten, sicheren Backup-Dateinamen.

    ``last_name``, ``last_file`` und ``last_path`` dürfen sich nicht
    widersprechen. Pfadangaben werden nicht still auf einen anderen Namen
    reduziert; ein absoluter ``last_path`` wird zusätzlich im Runner gegen das
    aktuelle Zielverzeichnis geprüft.
    """

    names: list[str] = []
    for field in ("last_name", "last_file", "last_path"):
        if field not in value:
            continue
        candidate = value[field]
        if not isinstance(candidate, str) or not candidate.strip():
            return None
        raw = candidate.strip()
        path = Path(raw)
        name = path.name
        if (
            name in {"", ".", ".."}
            or "/" in name
            or "\\" in name
            or ".." in path.parts
            or any(ord(char) < 32 or ord(char) == 127 for char in name)
        ):
            return None
        if field in {"last_name", "last_file"} and raw != name:
            return None
        if field == "last_path" and not path.is_absolute():
            return None
        names.append(name)
    if not names or len(set(names)) != 1:
        return None
    return names[0]


def valid_backup_digest(value: Any) -> bool:
    return isinstance(value, str) and re.fullmatch(r"[0-9a-f]{64}", value) is not None


_ALERT_KINDS = {"backup_failure", "missed_run", "post_publish"}
_ALERT_DETAILS = {
    "backup_error",
    "backup_warning",
    "status_warning",
    "scheduler_error",
    "manual_review_required",
    "missed_run",
    "backup_recovered",
    "schedule_recovered",
}


def _iso_timestamp(value: Any, *, allow_empty: bool = False) -> bool:
    if not isinstance(value, str):
        return False
    if not value:
        return allow_empty
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None


def _alert_detail(value: Any) -> bool:
    return isinstance(value, str) and value in _ALERT_DETAILS


def _alert_incident(value: Any, *, resolution: bool) -> bool:
    if not isinstance(value, dict):
        return False
    expected = {"since", "resolved_at", "detail"} if resolution else {"since", "detail"}
    if set(value) != expected or not _iso_timestamp(value["since"]):
        return False
    if resolution and not _iso_timestamp(value["resolved_at"]):
        return False
    return _alert_detail(value["detail"])


def _alert_event(value: Any) -> bool:
    if not isinstance(value, dict) or set(value) != {
        "id",
        "type",
        "kind",
        "since",
        "timestamp",
        "detail",
    }:
        return False
    return (
        type(value["id"]) is int
        and value["id"] > 0
        and value["type"] in {"activated", "resolved"}
        and value["kind"] in _ALERT_KINDS
        and _iso_timestamp(value["since"])
        and _iso_timestamp(value["timestamp"])
        and _alert_detail(value["detail"])
    )


def _alert_schema_error(value: dict[str, Any]) -> str | None:
    alerts = value.get("alerts", {})
    resolutions = value.get("resolutions", {})
    if not isinstance(alerts, dict) or not isinstance(resolutions, dict):
        return "Alertfelder sind keine JSON-Objekte"
    for kind, incident in alerts.items():
        if kind not in _ALERT_KINDS or not _alert_incident(incident, resolution=False):
            return f"Ungültiger aktiver Alert: {kind}"
    for kind, incident in resolutions.items():
        if kind not in _ALERT_KINDS or not _alert_incident(incident, resolution=True):
            return f"Ungültige Alert-Recovery: {kind}"
    for field in ("next_scheduled_for", "last_scheduled_completion"):
        if field in value and not _iso_timestamp(value[field], allow_empty=True):
            return f"Statusfeld {field} hat keinen gültigen Zeitstempel"
    event_id = value.get("alert_event_id", 0)
    if type(event_id) is not int or event_id < 0:
        return "alert_event_id ist keine nichtnegative Ganzzahl"
    event = value.get("alert_event", {})
    if event_id == 0:
        if event is not None and event != {}:
            return "Alert-Ereignis ohne gültige Ereignis-ID"
    elif not _alert_event(event) or event["id"] != event_id:
        return "Alert-Ereignis und Ereignis-ID passen nicht zusammen"
    return None


def _reject_json_constant(value: str) -> None:
    raise ValueError(f"Nicht endliche JSON-Zahl ist nicht erlaubt: {value}")


def _schema_error(value: Any) -> str | None:
    if not isinstance(value, dict):
        return "Status ist kein JSON-Objekt"
    if "state" not in value:
        return "Statusfeld state fehlt"
    for field in _STRING_FIELDS:
        if field in value and not isinstance(value[field], str):
            return f"Statusfeld {field} ist keine Zeichenkette"
    for field in _INTEGER_FIELDS:
        if field in value and (type(value[field]) is not int or value[field] < 0):
            return f"Statusfeld {field} ist keine nichtnegative Ganzzahl"
    for field in _NUMBER_FIELDS:
        number = value.get(field)
        if field in value and (
            isinstance(number, bool)
            or not isinstance(number, (int, float))
            or number < 0
            or (isinstance(number, float) and not math.isfinite(number))
        ):
            return f"Statusfeld {field} ist keine endliche nichtnegative Zahl"
    for field in _LIST_FIELDS:
        if field in value and (
            not isinstance(value[field], list)
            or any(not isinstance(item, str) for item in value[field])
        ):
            return f"Statusfeld {field} ist keine Liste von Zeichenketten"
    if value["state"] not in {"idle", "running", "success", "error", "cancelled"}:
        return "Statusfeld state hat einen unbekannten Wert"
    if value["state"] == "success" and backup_identity(value) is None:
        return "Erfolgsstatus ohne gültige Backup-Identität"
    if "durability" in value and value["durability"] not in {"fsynced", "unknown"}:
        return "Statusfeld durability hat einen unbekannten Wert"
    return _alert_schema_error(value)


class StatusStore:
    def __init__(
        self, directory: SafeDirectory | str | Path, filename: str = "status.json"
    ):
        self._owned_directory = not isinstance(directory, SafeDirectory)
        if isinstance(directory, SafeDirectory):
            self.directory = directory
            self.filename = filename
        else:
            path = Path(directory)
            if path.suffix == ".json":
                self.directory = SafeDirectory.open(path.parent)
                self.filename = path.name
            else:
                self.directory = SafeDirectory.open(path)
                self.filename = filename

    def close(self) -> None:
        if self._owned_directory:
            self.directory.close()

    def __del__(self) -> None:
        try:
            self.close()
        except Exception:
            pass

    def read(self) -> dict[str, Any]:
        """Kompatibilitätsansicht; für Retention read_with_state verwenden."""
        return self.read_with_state().value

    def read_with_state(self) -> StatusRead:
        """Unterscheidet fehlenden, gültigen und unbrauchbaren Status."""
        try:
            descriptor = self.directory.open_file(self.filename, os.O_RDONLY)
        except FileNotFoundError:
            return StatusRead({}, present=False, usable=True)
        except (SafePathError, OSError) as error:
            LOG.warning("Statusdatei nicht sicher lesbar: %s", error)
            return StatusRead({}, present=True, usable=False, error=str(error))

        try:
            handle = os.fdopen(descriptor, "r", encoding="utf-8")
        except Exception as error:
            os.close(descriptor)
            return StatusRead({}, present=True, usable=False, error=str(error))
        try:
            with handle:
                value = json.load(handle, parse_constant=_reject_json_constant)
            error = _schema_error(value)
            if error is not None:
                raise ValueError(error)
            return StatusRead(value, present=True, usable=True)
        except Exception as error:
            LOG.warning("Beschädigte Statusdatei wird quarantänisiert: %s", error)
            self._quarantine()
            return StatusRead({}, present=True, usable=False, error=str(error))

    def _quarantine(self) -> None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        name = f"status.corrupt-{stamp}-{secrets.token_hex(4)}.json"
        try:
            self.directory.rename(self.filename, name)
            self.directory.fsync()
        except FileNotFoundError:
            pass
        except Exception as error:
            LOG.warning("Status-Quarantäne fehlgeschlagen: %s", error)

    def write(self, status: dict[str, Any]) -> None:
        """Schreibt per dirfd-rename und meldet fsync-Fehler an den Aufrufer."""
        payload = dict(status)
        payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        temporary_name: str | None = None
        descriptor: int | None = None
        source_info: os.stat_result | None = None
        try:
            temporary_name, descriptor = self.directory.create_file(".status-", ".tmp")
            handle = os.fdopen(descriptor, "w", encoding="utf-8")
            descriptor = None  # ab hier schließt handle den Deskriptor
            try:
                json.dump(payload, handle, ensure_ascii=False, sort_keys=True)
                handle.write("\n")
                handle.flush()
                os.fchmod(handle.fileno(), 0o640)
                os.fsync(handle.fileno())
                source_info = os.fstat(handle.fileno())
                self.directory.assert_same_file(temporary_name, handle.fileno())
                self.directory.rename(temporary_name, self.filename)
                temporary_name = None
            finally:
                handle.close()
            self.directory.fsync()
        finally:
            if descriptor is not None:
                os.close(descriptor)
            if temporary_name is not None:
                try:
                    self.directory.unlink(
                        temporary_name, expected=source_info, missing_ok=True
                    )
                except Exception as error:
                    LOG.warning("Temporaere Statusdatei nicht entfernt: %s", error)
