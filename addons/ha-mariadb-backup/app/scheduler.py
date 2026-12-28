"""Täglicher Scheduler mit Zeitzone, DST, Retry und Uhr-Rechecks."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, time, timedelta, timezone
from typing import Callable
from zoneinfo import ZoneInfo

from .backup import (
    BackupAlreadyRunning,
    BackupCancelled,
    BackupPostPublishError,
    BackupResult,
    BackupRunner,
)
from .config import AppConfig
from .redaction import redact_text

LOG = logging.getLogger(__name__)
WAIT_RECHECK_SECONDS = 300


class DailySchedule:
    def __init__(self, hour: int, minute: int, tz_name: str):
        self.hour = hour
        self.minute = minute
        self.tz_name = tz_name

    @classmethod
    def from_config(cls, config: AppConfig) -> "DailySchedule":
        hour, minute = config.schedule_time
        return cls(hour, minute, config.timezone)

    def next_run(self, after: datetime) -> datetime:
        """Liefert den nächsten gültigen lokalen Termin als UTC-Zeitpunkt.

        Nicht existierende Zeiten bei der Sommerzeitumstellung werden übersprungen.
        Bei mehrdeutigen Zeiten wird der frühere Termin gewählt.
        """
        if after.tzinfo is None:
            after = after.replace(tzinfo=timezone.utc)
        after_utc = after.astimezone(timezone.utc)
        local_after = after_utc.astimezone(ZoneInfo(self.tz_name))
        candidates: list[datetime] = []
        for day_offset in range(370):
            date = local_after.date() + timedelta(days=day_offset)
            for fold in (0, 1):
                local_candidate = datetime.combine(
                    date, time(self.hour, self.minute), tzinfo=local_after.tzinfo
                ).replace(fold=fold)
                utc_candidate = local_candidate.astimezone(timezone.utc)
                roundtrip = utc_candidate.astimezone(local_after.tzinfo)
                if roundtrip.replace(tzinfo=None) != local_candidate.replace(tzinfo=None):
                    continue
                if utc_candidate > after_utc:
                    candidates.append(utc_candidate)
            if candidates:
                return min(candidates)
        raise RuntimeError("Kein gültiger Ausführungstermin gefunden")


class Scheduler:
    def __init__(
        self,
        config: AppConfig,
        runner: BackupRunner,
        *,
        stop_event: threading.Event | None = None,
        clock: Callable[[], datetime] | None = None,
    ):
        self.config = config
        self.runner = runner
        self.stop_event = stop_event or threading.Event()
        self.clock = clock or (lambda: datetime.now(timezone.utc))
        self.schedule = DailySchedule.from_config(config)

    def _safe_error(self, error: BaseException | str) -> str:
        return redact_text(error, (self.config.db_password,))

    def _run_backup(self) -> BackupResult | None:
        for attempt in range(1, self.config.retry_attempts + 1):
            if self.stop_event.is_set():
                return None
            try:
                result = self.runner.run()
                if result.warnings:
                    LOG.warning(
                        "Geplantes Backup veröffentlicht mit Warnungen: %s (%s Bytes): %s",
                        self._safe_error(result.path.name),
                        result.size_bytes,
                        " | ".join(
                            self._safe_error(warning) for warning in result.warnings
                        ),
                    )
                else:
                    LOG.info(
                        "Geplantes Backup erfolgreich: %s (%s Bytes)",
                        self._safe_error(result.path.name),
                        result.size_bytes,
                    )
                return result
            except BackupAlreadyRunning:
                LOG.info("Geplanter Lauf übersprungen: Ein Backup läuft bereits")
                return None
            except BackupCancelled:
                LOG.info("Geplanter Lauf durch Stoppsignal abgebrochen")
                return None
            except BackupPostPublishError as error:
                LOG.error(
                    "Backup veröffentlicht, aber Endprüfung fehlgeschlagen; "
                    "keine automatische Wiederholung: %s",
                    self._safe_error(error),
                )
                return None
            except Exception as error:
                LOG.error(
                    "Geplantes Backup fehlgeschlagen (Versuch %s/%s): %s",
                    attempt,
                    self.config.retry_attempts,
                    self._safe_error(error),
                )
                if attempt >= self.config.retry_attempts:
                    return None
                if self.stop_event.wait(self.config.retry_backoff_seconds):
                    return None
        return None

    def _wait_until(self, next_run: datetime) -> datetime | None:
        """Wartet in endlichen Schritten und liefert den tatsächlich fälligen Termin."""
        while not self.stop_event.is_set():
            now = self.clock()
            if now.tzinfo is None:
                now = now.replace(tzinfo=timezone.utc)
            # Bei einer Rückstellung kann ein früherer Termin entstehen.
            # Bei einer Vorwärtsstellung bleibt ein bereits überfälliger
            # alter Termin bestehen und wird nachgeholt statt verworfen.
            recalculated = self.schedule.next_run(now)
            if recalculated < next_run:
                next_run = recalculated
                LOG.info("Nächstes Backup nach Uhrkorrektur: %s", next_run.isoformat())
            remaining = (next_run - now).total_seconds()
            if remaining <= 0:
                return next_run
            if self.stop_event.wait(min(remaining, WAIT_RECHECK_SECONDS)):
                return None
        return None

    def run_forever(self) -> None:
        self.runner.evaluate_missed_run(self.clock())
        if self.config.run_on_start:
            self._run_backup()
        while not self.stop_event.is_set():
            next_run = self.schedule.next_run(self.clock())
            self.runner.record_schedule(next_run)
            LOG.info("Nächstes Backup: %s", next_run.isoformat())
            due_run = self._wait_until(next_run)
            if due_run is None:
                break
            if not self.stop_event.is_set():
                if due_run != next_run:
                    self.runner.record_schedule(due_run)
                result = self._run_backup()
                if not self.stop_event.is_set():
                    self.runner.record_scheduled_result(due_run, result)
