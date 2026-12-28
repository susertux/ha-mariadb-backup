"""Erstellung und sichere Veröffentlichung komprimierter MariaDB-Dumps."""

from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import logging
import os
import re
import secrets
import stat
import threading
import zlib
from contextlib import contextmanager
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Iterator

from .alerting import (
    BACKUP_FAILURE,
    POST_PUBLISH,
    capture_alert_state,
    evaluate_missed_run as evaluate_missed,
    record_backup_outcome,
    record_schedule as write_schedule,
    record_scheduled_result as write_scheduled_result,
)
from .config import AppConfig
from .redaction import redact_text, redact_value
from .metadata import (
    MetadataError,
    validate_current_user,
    validate_no_active_role,
    validate_data_grants,
)
from .process import run_process
from .safefs import SafeDirectory, SafePathError
from .status import StatusStore, backup_identity, valid_backup_digest

LOG = logging.getLogger(__name__)

LOCK_NAME = ".backup.lock"
TEMP_PREFIX = ".dump-"
TEMP_SUFFIX = ".sql.gz.tmp"
FORMAT_VERSION = "split-v2"
BACKUP_SCOPE = "tables-views-data"
EXCLUDED_OBJECTS = ("events", "routines", "triggers")
DDL_EXCLUSION_NOTICE = (
    b"-- HA_MARIADB_BACKUP_SECTION=ddl\n"
    b"-- Scope: tables-views-data; excluded objects: events, routines, triggers\n"
)
MAX_DDL_BYTES = 64 * 1024 * 1024
MAX_QUERY_BYTES = 1024 * 1024


class BackupError(RuntimeError):
    """Der Dump wurde nicht erfolgreich erstellt."""


class BackupAlreadyRunning(BackupError):
    """Ein anderer Prozess hält den Backup-Lock."""


class BackupCancelled(BackupError):
    """Der Dump wurde durch ein Stoppsignal abgebrochen."""


class BackupPostPublishError(BackupError):
    """Veröffentlicht, aber die Enddatei ist nicht verifizierbar."""

    def __init__(
        self,
        message: str,
        *,
        final_path: Path,
        recovery_path: Path | None,
    ):
        super().__init__(message)
        self.final_path = final_path
        self.recovery_path = recovery_path


@dataclass(frozen=True)
class BackupResult:
    path: Path
    size_bytes: int
    sha256: str
    started_at: datetime
    finished_at: datetime
    deleted_files: tuple[str, ...] = ()
    warnings: tuple[str, ...] = ()
    status_written: bool = True
    durability: str = "fsynced"
    format_version: str = FORMAT_VERSION
    ddl_sha256: str = ""
    ddl_size_bytes: int = 0
    object_counts: tuple[tuple[str, int], ...] = ()
    scope: str = BACKUP_SCOPE
    excluded_objects: tuple[str, ...] = EXCLUDED_OBJECTS


@dataclass(frozen=True)
class _DumpPayload:
    warnings: tuple[str, ...]
    data_sha256: str
    data_size_bytes: int
    ddl_sha256: str
    ddl_size_bytes: int
    object_counts: tuple[tuple[str, int], ...]


@dataclass(frozen=True)
class _ClientConfig:
    argument: str
    descriptor: int


class _SectionWriter:
    """Schreibt einen gzip-Abschnitt und hasht seinen dekomprimierten Inhalt."""

    def __init__(
        self,
        output: Any,
        capture: Any | None = None,
        *,
        max_bytes: int | None = None,
    ):
        self.output = output
        self.capture = capture
        self.max_bytes = max_bytes
        self.digest = hashlib.sha256()
        self.bytes_written = 0

    def write(self, data: bytes) -> None:
        if self.max_bytes is not None and self.bytes_written + len(data) > self.max_bytes:
            raise BackupError("DDL-Abschnitt überschreitet das Größenlimit")
        self.output.write(data)
        if self.capture is not None:
            self.capture.write(data)
        self.digest.update(data)
        self.bytes_written += len(data)

    def hexdigest(self) -> str:
        return self.digest.hexdigest()


class BackupRunner:
    def __init__(
        self,
        config: AppConfig,
        cancel_event: threading.Event | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.config = config
        self.target_dir = Path(config.target_dir)
        self.lock_path = self.target_dir / LOCK_NAME
        self.cancel_event = cancel_event
        self.clock = clock or (lambda: datetime.now().astimezone())

    def _now(self) -> datetime:
        value = self.clock()
        if value.tzinfo is None:
            return value.astimezone()
        return value

    def _secret_values(self) -> tuple[str | None, ...]:
        return (self.config.db_password,)

    def _safe_error(self, error: BaseException | str) -> str:
        return redact_text(error, self._secret_values())

    def _safe_payload(self, payload: dict[str, Any]) -> dict[str, Any]:
        return redact_value(payload, self._secret_values())

    @contextmanager
    def _locked(self) -> Iterator[SafeDirectory]:
        directory = SafeDirectory.open(
            self.target_dir,
            allowed_root=self.config.target_root,
            root_device=self.config.target_root_device,
            root_inode=self.config.target_root_inode,
        )
        lock_descriptor: int | None = None
        try:
            lock_descriptor = directory.open_file(
                LOCK_NAME, os.O_RDWR | os.O_CREAT, 0o600
            )
            os.fchmod(lock_descriptor, 0o600)
            try:
                fcntl.flock(lock_descriptor, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as error:
                raise BackupAlreadyRunning(
                    "Ein anderer Backup-Prozess hält bereits den Lock"
                ) from error
            yield directory
        finally:
            if lock_descriptor is not None:
                try:
                    fcntl.flock(lock_descriptor, fcntl.LOCK_UN)
                except OSError:
                    pass
                os.close(lock_descriptor)
            directory.close()

    def run(self) -> BackupResult:
        try:
            with self._locked() as directory:
                alert_state: dict[str, Any] = {}
                try:
                    result = self._run_locked(directory, alert_state=alert_state)
                except (BackupAlreadyRunning, BackupCancelled):
                    raise
                except Exception as error:
                    self._record_alert_safely(directory, alert_state, error=error)
                    raise
                self._record_alert_safely(directory, alert_state, result=result)
                return result
        except (BackupAlreadyRunning, BackupCancelled, BackupError):
            raise
        except Exception as error:
            raise BackupError(self._safe_error(error)) from error

    def _record_alert_safely(
        self,
        directory: SafeDirectory,
        alert_state: dict[str, Any],
        *,
        result: BackupResult | None = None,
        error: BaseException | None = None,
    ) -> None:
        try:
            record_backup_outcome(
                directory,
                alert_state,
                self._secret_values(),
                result=result,
                error=error,
                now=self._now() if error is not None else None,
                kind=(
                    POST_PUBLISH
                    if error is not None
                    and (
                        alert_state.get("post_publish")
                        or isinstance(error, BackupPostPublishError)
                    )
                    else BACKUP_FAILURE
                ),
            )
        except Exception as alert_error:
            LOG.warning(
                "Alert-Statusaktualisierung fehlgeschlagen: %s",
                self._safe_error(alert_error),
            )

    def evaluate_missed_run(self, now: datetime) -> None:
        self._update_schedule_alert(evaluate_missed, now=now)

    def record_schedule(self, next_run: datetime) -> None:
        self._update_schedule_alert(write_schedule, next_run=next_run)

    def record_scheduled_result(
        self, scheduled_for: datetime, result: BackupResult | None
    ) -> None:
        self._update_schedule_alert(
            write_scheduled_result,
            scheduled_for=scheduled_for,
            result=result,
        )

    def _update_schedule_alert(
        self, function: Callable[..., bool], **kwargs: Any
    ) -> None:
        try:
            with self._locked() as directory:
                function(directory, self._secret_values(), **kwargs)
        except BackupAlreadyRunning:
            LOG.info("Alert-Statusupdate übersprungen: Ein Backup läuft bereits")
        except Exception as error:
            LOG.warning(
                "Alert-Statusupdate fehlgeschlagen: %s",
                self._safe_error(error),
            )

    def _previous_success_identity(
        self, previous: dict[str, Any], directory: SafeDirectory
    ) -> str | None:
        """Liefert nur eine für Retention vertrauenswürdige Vorher-Identität."""

        if previous.get("state") != "success":
            return None
        identity = backup_identity(previous)
        if identity is None or not valid_backup_digest(previous.get("last_sha256")):
            return None
        size = previous.get("last_size_bytes")
        if type(size) is not int or size < 0:
            return None
        if not isinstance(previous.get("last_success"), str) or not previous["last_success"]:
            return None
        raw_path = previous.get("last_path")
        if not isinstance(raw_path, str):
            return None
        path = Path(raw_path)
        if not path.is_absolute() or path.parent != directory.path or path.name != identity:
            return None
        return identity

    def _run_locked(
        self,
        directory: SafeDirectory,
        *,
        alert_state: dict[str, Any] | None = None,
    ) -> BackupResult:
        if self.cancel_event is not None and self.cancel_event.is_set():
            raise BackupCancelled("Backup vor dem Start abgebrochen")
        status = StatusStore(directory)
        status_read = status.read_with_state()
        previous = status_read.value
        if alert_state is not None:
            alert_state.update(capture_alert_state(previous))
        previous_identity = self._previous_success_identity(previous, directory)
        previous_status_unusable = status_read.present and previous_identity is None
        started = self._now()
        temporary_name: str | None = None
        temporary_descriptor: int | None = None
        temporary_info: os.stat_result | None = None
        final_path: Path | None = None
        published = False
        remove_temporary = True
        try:
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise BackupCancelled("Backup vor dem Status-Schreiben abgebrochen")
            status.write(self._safe_payload(self._attempt_status(previous, "running", started)))
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise BackupCancelled("Backup vor der Temp-Cleanup-Prüfung abgebrochen")
            self._preserve_stale_temporary_files(directory)
            temporary_name, temporary_descriptor = directory.create_file(
                TEMP_PREFIX, TEMP_SUFFIX
            )
            temporary_info = os.fstat(temporary_descriptor)
            dump_payload = self._dump_to_gzip(
                directory, temporary_name, temporary_descriptor
            )
            size, sha256 = self._verify_and_hash(temporary_descriptor)
            if self.cancel_event is not None and self.cancel_event.is_set():
                raise BackupCancelled("Backup vor der Veröffentlichung abgebrochen")
            final_name = self._final_name(started)
            final_path = directory.path / final_name
            publish_warnings, durability, remove_temporary = self._publish(
                directory, temporary_name, temporary_descriptor, final_name
            )
            published = True
            if alert_state is not None:
                alert_state["post_publish"] = True
            finished = self._now()
            status_warnings = (
                (
                    "Vorheriger Status unbrauchbar; Retention übersprungen: "
                    + self._safe_error(status_read.error or "unbekannter Lesefehler"),
                )
                if previous_status_unusable
                else ()
            )
            result = BackupResult(
                path=final_path,
                size_bytes=size,
                sha256=sha256,
                started_at=started,
                finished_at=finished,
                warnings=tuple(
                    self._safe_error(warning)
                    for warning in (
                        *dump_payload.warnings,
                        *publish_warnings,
                        *status_warnings,
                    )
                ),
                durability=durability,
                format_version=FORMAT_VERSION,
                ddl_sha256=dump_payload.ddl_sha256,
                ddl_size_bytes=dump_payload.ddl_size_bytes,
                object_counts=dump_payload.object_counts,
            )

            # Erst nach Veröffentlichung und erfolgreichem Status-Commit darf
            # Retention ältere Dateien löschen.
            try:
                status.write(self._safe_payload(self._success_status(result, previous)))
            except Exception as error:
                LOG.error(
                    "Backup veröffentlicht, aber Status nicht schreibbar: %s",
                    self._safe_error(error),
                )
                return replace(
                    result,
                    warnings=result.warnings
                    + ("Status nach dem Backup nicht schreibbar; Retention übersprungen",),
                    status_written=False,
                )

            if previous_identity is None:
                # Auch ein fehlender Status ist bei vorhandenem Dateibestand
                # kein Freifahrschein für Retention.
                pass
            elif result.durability == "fsynced":
                if self.cancel_event is not None and self.cancel_event.is_set():
                    result = replace(
                        result,
                        warnings=result.warnings
                        + ("Retention nach Stoppsignal übersprungen",),
                    )
                else:
                    try:
                        deleted, retention_warnings = self._apply_retention(
                            directory, final_name, previous, finished
                        )
                    except Exception as error:
                        # Auch ein unerwarteter Retention-Fehler darf den
                        # veröffentlichten Dump nicht in einen falschen
                        # Vor-Veröffentlichungs-Fehler verwandeln.
                        deleted = ()
                        retention_warnings = [
                            "Retention unerwartet abgebrochen; Dateibestand und Status prüfen: "
                            + self._safe_error(error)
                        ]
                    result = replace(
                        result,
                        deleted_files=deleted,
                        warnings=result.warnings + tuple(retention_warnings),
                    )
            else:
                result = replace(
                    result,
                    warnings=result.warnings
                    + ("Retention wegen unbekannter Dauerhaftigkeit übersprungen",),
                )

            # Die Aktualisierung der Retention-Informationen ist best-effort.
            # Ein Fehler macht den bereits veröffentlichten Dump nicht rückgängig.
            try:
                status.write(self._safe_payload(self._success_status(result, previous)))
            except Exception as error:
                LOG.error("Statusaktualisierung nach Retention fehlgeschlagen: %s", self._safe_error(error))
                result = replace(
                    result,
                    warnings=result.warnings
                    + ("Finale Statusaktualisierung nicht schreibbar",),
                    status_written=False,
                )
            return result
        except BackupPostPublishError as error:
            published = True
            remove_temporary = False
            details = {
                "post_publish_path": str(error.final_path),
                "durability": "unknown",
            }
            if error.recovery_path is not None:
                details["recovery_file"] = str(error.recovery_path)
            self._write_error_status(
                status,
                previous,
                "error",
                self._safe_error(error),
                details=details,
            )
            raise
        except BackupCancelled as error:
            self._write_error_status(status, previous, "cancelled", self._safe_error(error))
            raise
        except Exception as error:
            if published:
                # Dieser Pfad ist eine letzte Absicherung: nach einer
                # Veröffentlichung niemals Retention oder alte Dateien löschen.
                self._write_error_status(
                    status,
                    previous,
                    "error",
                    self._safe_error(error),
                    details={"post_publish_path": str(final_path)},
                )
                raise BackupPostPublishError(
                    f"Backup {final_path} wurde veröffentlicht, aber die "
                    "Nachverarbeitung fehlgeschlagen; Dateibestand und Status "
                    f"müssen geprüft werden: {self._safe_error(error)}",
                    final_path=final_path,
                    recovery_path=None,
                ) from error
            self._write_error_status(
                status, previous, "error", self._safe_error(error)
            )
            if isinstance(error, BackupError):
                raise
            raise BackupError(self._safe_error(error)) from error
        finally:
            if temporary_descriptor is not None:
                os.close(temporary_descriptor)
            if temporary_name is not None and (not published or remove_temporary):
                try:
                    directory.unlink(
                        temporary_name, expected=temporary_info, missing_ok=True
                    )
                except Exception as error:
                    LOG.warning(
                        "Temporaere Dump-Datei nicht entfernt: %s",
                        self._safe_error(error),
                    )

    def _attempt_status(
        self, previous: dict[str, Any], state: str, started: datetime
    ) -> dict[str, Any]:
        status = self._previous_success_fields(previous)
        status.update(
            {
                "state": state,
                "last_attempt": started.isoformat(),
                "attempt_started_at": started.isoformat(),
                "target": str(self.target_dir),
            }
        )
        return status

    @staticmethod
    def _previous_success_fields(previous: dict[str, Any]) -> dict[str, Any]:
        return {
            key: previous[key]
            for key in (
                "last_file",
                "last_path",
                "last_name",
                "last_size_bytes",
                "last_sha256",
                "last_ddl_sha256",
                "last_ddl_size_bytes",
                "format_version",
                "backup_scope",
                "excluded_objects",
                "ddl_object_counts",
                "last_started_at",
                "last_finished_at",
                "last_attempt",
                "last_success",
                "last_failure",
                "duration_seconds",
                "retention_deleted",
                "post_publish_path",
                "recovery_file",
                "alerts",
                "resolutions",
                "next_scheduled_for",
                "last_scheduled_completion",
                "alert_event_id",
                "alert_event",
            )
            if key in previous
        }

    def _write_error_status(
        self,
        status: StatusStore,
        previous: dict[str, Any],
        state: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        finished = self._now()
        payload = self._previous_success_fields(previous)
        payload.update(
            {
                "state": state,
                "error": message,
                "last_attempt": finished.isoformat(),
                "last_failure": finished.isoformat(),
                "attempt_finished_at": finished.isoformat(),
            }
        )
        if details:
            payload.update(details)
        try:
            status.write(self._safe_payload(payload))
        except Exception as status_error:
            LOG.error(
                "Fehlerstatus nicht schreibbar: %s", self._safe_error(status_error)
            )

    @staticmethod
    def _success_status(
        result: BackupResult, previous: dict[str, Any]
    ) -> dict[str, Any]:
        status = {
            "state": "success",
            "last_file": result.path.name,
            "last_path": str(result.path),
            "last_name": result.path.name,
            "last_size_bytes": result.size_bytes,
            "last_sha256": result.sha256,
            "last_ddl_sha256": result.ddl_sha256,
            "last_ddl_size_bytes": result.ddl_size_bytes,
            "format_version": result.format_version,
            "backup_scope": result.scope,
            "excluded_objects": list(result.excluded_objects),
            "ddl_object_counts": [f"{key}={value}" for key, value in result.object_counts],
            "last_attempt": result.started_at.isoformat(),
            "last_success": result.finished_at.isoformat(),
            "last_started_at": result.started_at.isoformat(),
            "last_finished_at": result.finished_at.isoformat(),
            "duration_seconds": max(
                0.0, (result.finished_at - result.started_at).total_seconds()
            ),
            "deleted_files": list(result.deleted_files),
            "retention_deleted": list(result.deleted_files),
            "warnings": list(result.warnings),
            "durability": result.durability,
        }
        for key in (
            "alerts",
            "resolutions",
            "next_scheduled_for",
            "last_scheduled_completion",
            "alert_event_id",
            "alert_event",
        ):
            if key in previous:
                status[key] = previous[key]
        if previous.get("alerts", {}).get("post_publish"):
            for key in ("post_publish_path", "recovery_file"):
                if key in previous:
                    status[key] = previous[key]
        return status

    def _final_name(self, started: datetime) -> str:
        stamp = started.astimezone(timezone.utc).strftime("%Y%m%d-%H%M%S-%f")
        return f"{self.config.db_name}-{stamp}-{secrets.token_hex(8)}.sql.gz"

    def _preserve_stale_temporary_files(self, directory: SafeDirectory) -> None:
        """Meldet Alt-Tempdateien, löscht aber keine mögliche Recovery-Kopie."""
        try:
            names = directory.listdir()
        except Exception as error:
            LOG.warning("Tempdateien nicht auflistbar: %s", self._safe_error(error))
            return
        for name in names:
            if not (name.startswith(TEMP_PREFIX) and name.endswith(TEMP_SUFFIX)):
                continue
            try:
                directory.stat(name)
                LOG.warning(
                    "Verwaiste Tempdatei bleibt zur manuellen Prüfung erhalten: %s",
                    name,
                )
            except FileNotFoundError:
                continue
            except Exception as error:
                LOG.warning(
                    "Verwaiste Tempdatei nicht prüfbar (%s): %s",
                    name,
                    self._safe_error(error),
                )

    def _write_client_config_descriptor(
        self, descriptor: int, content: str | None = None
    ) -> None:
        """Übernimmt einen exklusiv geöffneten Deskriptor und schließt ihn."""
        try:
            os.fchmod(descriptor, 0o600)
            with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
                descriptor = -1
                handle.write(self._client_config() if content is None else content)
                handle.flush()
                os.fsync(handle.fileno())
        finally:
            if descriptor >= 0:
                os.close(descriptor)

    @staticmethod
    def _option_value(value: str) -> str:
        return (
            value.replace("\\", "\\\\")
            .replace('"', '\\"')
            .replace("\n", "\\n")
            .replace("\r", "\\r")
        )

    def _client_config_for(self, user: str, password: str) -> str:
        return (
            "[client]\n"
            f"user=\"{self._option_value(user)}\"\n"
            f"password=\"{self._option_value(password)}\"\n"
            f"host=\"{self._option_value(self.config.db_host)}\"\n"
            f"port={self.config.db_port}\n"
        )

    def _client_config(self) -> str:
        return self._client_config_for(self.config.db_user, self.config.db_password)

    @contextmanager
    def _client_config_fd(self, user: str, password: str) -> Iterator[_ClientConfig]:
        if not hasattr(os, "memfd_create"):
            raise BackupError("Anonyme Client-Konfiguration wird von diesem System nicht unterstützt")
        descriptor = os.memfd_create("ha-mariadb-backup-cnf", 0)
        try:
            os.set_inheritable(descriptor, False)
            duplicate = os.dup(descriptor)
            self._write_client_config_descriptor(
                duplicate, self._client_config_for(user, password)
            )
            os.lseek(descriptor, 0, os.SEEK_SET)
            yield _ClientConfig(f"/proc/self/fd/{descriptor}", descriptor)
        finally:
            os.close(descriptor)

    def _run_query(self, client: _ClientConfig, query: str) -> str:
        """Führt eine kleine Metadatenabfrage ohne Passwort in argv aus."""

        if self.cancel_event is not None and self.cancel_event.is_set():
            raise BackupCancelled("Backup vor der Metadatenabfrage abgebrochen")
        command = [
            self.config.mariadb_binary,
            f"--defaults-extra-file={client.argument}",
            "--batch",
            "--raw",
            "--skip-column-names",
            f"--execute={query}",
        ]
        try:
            os.lseek(client.descriptor, 0, os.SEEK_SET)
            result = run_process(
                command,
                timeout_seconds=self.config.dump_timeout_seconds,
                cancel_event=self.cancel_event,
                stdout_limit=MAX_QUERY_BYTES,
                stderr_limit=MAX_QUERY_BYTES,
                stderr_keep=MAX_QUERY_BYTES,
                pass_fds=(client.descriptor,),
            )
        except OSError as error:
            raise BackupError(self._safe_error(error)) from error
        if result.timed_out:
            raise BackupError(
                f"Metadatenabfrage wurde nach {self.config.dump_timeout_seconds} Sekunden beendet"
            )
        if result.cancelled or (
            self.cancel_event is not None and self.cancel_event.is_set()
        ):
            raise BackupCancelled("Backup während der Metadatenabfrage abgebrochen")
        if result.stdout_overflow or result.stderr_overflow:
            raise BackupError("Metadatenabfrage überschreitet das Ausgabe-Limit")
        if result.returncode is None:
            raise BackupError("Metadatenabfrage konnte nicht beendet werden")
        if result.returncode != 0:
            detail = self._safe_error(result.stderr.decode("utf-8", "replace").strip())
            suffix = f": {detail}" if detail else ""
            raise BackupError(f"Metadatenabfrage endete mit Code {result.returncode}{suffix}")
        try:
            return result.stdout.decode("utf-8")
        except UnicodeDecodeError as error:
            raise BackupError("Metadatenabfrage lieferte kein UTF-8") from error

    def _preflight(self, client: _ClientConfig) -> None:
        if not self.config.db_password:
            raise BackupError("Die externe Secret-Datei muss ein gültiges Passwort liefern")
        try:
            validate_current_user(
                self._run_query(client, "SELECT CURRENT_USER()"),
                self.config.db_user,
            )
            validate_no_active_role(
                self._run_query(client, "SELECT CURRENT_ROLE() IS NULL")
            )
            validate_data_grants(
                self._run_query(client, "SHOW GRANTS"),
                self.config.db_name,
                self.config.db_user,
            )
        except MetadataError as error:
            raise BackupError(f"Datenbankrechte nicht ausreichend: {error}") from error

    def _new_gzip_member(self, raw_output: Any) -> gzip.GzipFile:
        return gzip.GzipFile(
            filename="",
            mode="wb",
            fileobj=raw_output,
            compresslevel=self.config.gzip_level,
            mtime=0,
        )

    def _dump_to_gzip(
        self, directory: SafeDirectory, temporary_name: str, temporary_descriptor: int
    ) -> _DumpPayload:
        """Schreibt Daten, Ausschlussvermerk und Manifest als gzip-Member."""

        directory.assert_same_file(temporary_name, temporary_descriptor)
        with self._client_config_fd(
            self.config.db_user, self.config.db_password
        ) as client:
            self._preflight(client)
            data_command = [
                self.config.dump_binary,
                f"--defaults-extra-file={client.argument}",
                "--single-transaction",
                "--quick",
                "--skip-lock-tables",
                "--skip-triggers",
                "--skip-routines",
                "--skip-events",
                "--default-character-set=utf8mb4",
                "--hex-blob",
                "--databases",
                self.config.db_name,
            ]
            raw_output = None
            data_member = None
            ddl_member = None
            manifest_member = None
            try:
                raw_output = os.fdopen(os.dup(temporary_descriptor), "wb")

                data_member = self._new_gzip_member(raw_output)
                data_writer = _SectionWriter(data_member)
                # Kein Präfix vor der Dump-Ausgabe: MariaDB kann eine
                # Sandbox-Direktive in der ersten Zeile erwarten.
                data_warnings = self._execute_dump_stream(
                    data_command,
                    data_writer,
                    pass_fds=(client.descriptor,),
                )
                data_writer.write(b"\n")
                data_member.close()
                data_member = None

                ddl_member = self._new_gzip_member(raw_output)
                ddl_writer = _SectionWriter(ddl_member, max_bytes=MAX_DDL_BYTES)
                ddl_writer.write(DDL_EXCLUSION_NOTICE)
                ddl_member.close()
                ddl_member = None

                manifest = {
                    "format": FORMAT_VERSION,
                    "scope": BACKUP_SCOPE,
                    "excluded_objects": list(EXCLUDED_OBJECTS),
                    "data_sha256": data_writer.hexdigest(),
                    "data_size_bytes": data_writer.bytes_written,
                    "ddl_sha256": ddl_writer.hexdigest(),
                    "ddl_size_bytes": ddl_writer.bytes_written,
                    "objects": {},
                }
                manifest_member = self._new_gzip_member(raw_output)
                manifest_writer = _SectionWriter(manifest_member)
                manifest_writer.write(b"-- HA_MARIADB_BACKUP_SECTION=manifest\n")
                manifest_writer.write(
                    b"-- HA_MARIADB_BACKUP_MANIFEST="
                    + json.dumps(
                        manifest, ensure_ascii=False, sort_keys=True, separators=(",", ":")
                    ).encode("utf-8")
                    + b"\n"
                )
                manifest_member.close()
                manifest_member = None
                raw_output.flush()
                os.fsync(temporary_descriptor)
                return _DumpPayload(
                    warnings=tuple(data_warnings),
                    data_sha256=data_writer.hexdigest(),
                    data_size_bytes=data_writer.bytes_written,
                    ddl_sha256=ddl_writer.hexdigest(),
                    ddl_size_bytes=ddl_writer.bytes_written,
                    object_counts=(),
                )
            finally:
                for member in (data_member, ddl_member, manifest_member):
                    if member is not None:
                        try:
                            member.close()
                        except Exception:
                            pass
                if raw_output is not None:
                    try:
                        raw_output.close()
                    except Exception:
                        pass

    def _execute_dump_stream(
        self,
        command: list[str],
        writer: _SectionWriter,
        *,
        pass_fds: tuple[int, ...] = (),
    ) -> list[str]:
        """Führt einen Dump-Prozess aus und streamt ihn in einen Abschnitt."""

        if self.cancel_event is not None and self.cancel_event.is_set():
            raise BackupCancelled("Backup vor dem Start abgebrochen")
        try:
            for descriptor in pass_fds:
                os.lseek(descriptor, 0, os.SEEK_SET)
            result = run_process(
                command,
                timeout_seconds=self.config.dump_timeout_seconds,
                cancel_event=self.cancel_event,
                stderr_keep=65536,
                stdout_handler=writer.write,
                pass_fds=pass_fds,
            )
        except BackupError:
            raise
        except Exception as error:
            raise BackupError(self._safe_error(error)) from error
        if result.timed_out:
            raise BackupError(
                f"mariadb-dump wurde nach {self.config.dump_timeout_seconds} Sekunden beendet"
            )
        if result.cancelled or (
            self.cancel_event is not None and self.cancel_event.is_set()
        ):
            raise BackupCancelled("Backup durch Stoppsignal abgebrochen")
        if result.stdout_overflow or result.stderr_overflow:
            raise BackupError("Dump-Ausgabe überschreitet das Größenlimit")
        if result.returncode is None:
            raise BackupError("mariadb-dump konnte nicht beendet werden")
        stderr = result.stderr.decode("utf-8", errors="replace").strip()
        if result.returncode != 0:
            detail = f": {self._safe_error(stderr)}" if stderr else ""
            raise BackupError(f"mariadb-dump endete mit Code {result.returncode}{detail}")
        if result.stdout_size == 0:
            raise BackupError("mariadb-dump hat keine SQL-Daten erzeugt")
        if stderr:
            return [f"mariadb-dump meldete trotz Exit 0: {self._safe_error(stderr)}"]
        return []

    def _verify_and_hash(self, descriptor: int) -> tuple[int, str]:
        info = os.fstat(descriptor)
        if not stat.S_ISREG(info.st_mode) or info.st_size == 0:
            raise BackupError("Die erzeugte gzip-Datei ist leer oder keine reguläre Datei")
        digest = hashlib.sha256()
        os.lseek(descriptor, 0, os.SEEK_SET)
        while True:
            chunk = os.read(descriptor, 1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
        duplicate: int | None = None
        try:
            os.lseek(descriptor, 0, os.SEEK_SET)
            duplicate = os.dup(descriptor)
            raw_input = os.fdopen(duplicate, "rb")
            duplicate = None  # raw_input schließt den Deskriptor
            with raw_input:
                with gzip.GzipFile(fileobj=raw_input, mode="rb") as gzip_input:
                    while gzip_input.read(1024 * 1024):
                        pass
        except (OSError, EOFError, zlib.error) as error:
            raise BackupError(f"gzip-Integritätsprüfung fehlgeschlagen: {error}") from error
        finally:
            if duplicate is not None:
                os.close(duplicate)
            os.lseek(descriptor, 0, os.SEEK_END)
        return info.st_size, digest.hexdigest()

    def _preserve_recovery_temp(
        self,
        directory: SafeDirectory,
        temporary_name: str,
        temporary_descriptor: int,
    ) -> Path | None:
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        recovery_name = f".recovery-{stamp}-{secrets.token_hex(8)}.sql.gz"
        renamed = False
        try:
            directory.assert_same_file(temporary_name, temporary_descriptor)
            directory.rename(temporary_name, recovery_name)
            renamed = True
            directory.fsync()
        except Exception as error:
            LOG.error("Recovery-Tempdatei nicht sicher umbenannt: %s", self._safe_error(error))
        return directory.path / recovery_name if renamed else None

    def _publish(
        self,
        directory: SafeDirectory,
        temporary_name: str,
        temporary_descriptor: int,
        final_name: str,
    ) -> tuple[list[str], str, bool]:
        try:
            source_info = directory.assert_same_file(
                temporary_name, temporary_descriptor
            )
            # Hard-Link im selben Verzeichnis: atomar und ohne Überschreiben.
            directory.link(temporary_name, final_name)
        except FileExistsError as error:
            raise BackupError(
                f"Ziel existiert bereits; nichts überschrieben: {final_name}"
            ) from error
        except Exception as error:
            raise BackupError(self._safe_error(error)) from error

        warnings: list[str] = []
        durability = "fsynced"
        try:
            directory.fsync()
        except Exception as error:
            durability = "unknown"
            warnings.append(
                "Verzeichnis-fsync nach Veröffentlichung fehlgeschlagen: "
                + self._safe_error(error)
            )

        try:
            final_info = directory.stat(final_name)
            if (final_info.st_dev, final_info.st_ino) != (
                source_info.st_dev,
                source_info.st_ino,
            ):
                raise SafePathError("Veröffentlichte Datei hat eine andere Inode")
        except Exception as error:
            recovery_path = self._preserve_recovery_temp(
                directory, temporary_name, temporary_descriptor
            )
            recovery_text = (
                str(recovery_path)
                if recovery_path is not None
                else "Tempdatei bleibt unverändert zur manuellen Recovery erhalten"
            )
            raise BackupPostPublishError(
                f"Veröffentlichte Datei nicht verifizierbar: {error}; "
                f"Recovery: {recovery_text}; keine Retention",
                final_path=directory.path / final_name,
                recovery_path=recovery_path,
            ) from error

        remove_temporary = True
        try:
            directory.unlink(temporary_name, expected=source_info, missing_ok=True)
        except Exception as error:
            warnings.append(f"Tempdatei nach Veröffentlichung nicht entfernt: {error}")
        try:
            directory.fsync()
        except Exception as error:
            durability = "unknown"
            warnings.append(f"Verzeichnis-fsync nach Temp-Cleanup fehlgeschlagen: {error}")
        return warnings, durability, remove_temporary

    def _apply_retention(
        self,
        directory: SafeDirectory,
        final_name: str,
        previous: dict[str, Any],
        now: datetime,
    ) -> tuple[tuple[str, ...], list[str]]:
        if self.config.retention_days == 0:
            return (), []
        warnings: list[str] = []
        protected = {final_name}
        previous_name = self._previous_success_identity(previous, directory)
        if previous_name is None:
            return (), ["Retention ohne konsistenten vorherigen Erfolgsstatus übersprungen"]
        protected.add(previous_name)

        pattern = re.compile(
            rf"^{re.escape(self.config.db_name)}-"
            r"\d{8}-\d{6}-\d{6}(?:-[0-9a-f]{16})?\.sql\.gz$"
        )
        try:
            names = directory.listdir()
        except Exception as error:
            return (), [f"Retention nicht auflistbar; keine Dateien gelöscht: {error}"]

        candidates: list[tuple[float, str, os.stat_result]] = []
        for name in names:
            if name in protected or not pattern.match(name):
                continue
            try:
                info = directory.stat(name)
                candidates.append((info.st_mtime, name, info))
            except FileNotFoundError:
                continue
            except Exception as error:
                warnings.append(f"Retention: Datei nicht prüfbar, übersprungen ({name}): {error}")

        # Mindestens die neueste bereits vorhandene Datei bleibt zusätzlich
        # zum neuen Dump und zum zuletzt gemeldeten Erfolg erhalten.
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        if candidates:
            protected.add(candidates[0][1])

        cutoff = (now - timedelta(days=self.config.retention_days)).timestamp()
        deleted: list[str] = []
        for modified, name, info in candidates:
            if name in protected or modified >= cutoff:
                continue
            if self.cancel_event is not None and self.cancel_event.is_set():
                warnings.append("Retention nach Stoppsignal abgebrochen")
                break
            try:
                directory.unlink(name, expected=info)
                deleted.append(name)
                LOG.info("Alter Dump entfernt: %s", name)
            except FileNotFoundError:
                continue
            except Exception as error:
                warnings.append(f"Retention: Datei nicht gelöscht ({name}): {error}")
        return tuple(deleted), warnings
