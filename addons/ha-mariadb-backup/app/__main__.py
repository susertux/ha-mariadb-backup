"""Kommandozeilen-Einstieg für Add-on und lokale Tests."""

from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import threading
from datetime import datetime, timezone
from pathlib import Path

from .alerting import (
    DETAIL_SCHEDULER_ERROR,
    capture_alert_state,
    record_backup_outcome,
)
from .backup import (
    BackupAlreadyRunning,
    BackupCancelled,
    BackupError,
    BackupPostPublishError,
    BackupRunner,
)
from .config import AppConfig, ConfigError, load_config
from .redaction import redact_text, redact_value
from .scheduler import Scheduler
from .status import StatusStore

LOG = logging.getLogger(__name__)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Zeitgesteuerte MariaDB-SQL-Backups")
    parser.add_argument(
        "--config",
        default=os.environ.get("HA_MARIADB_BACKUP_CONFIG", "/data/options.json"),
        help="Pfad zur JSON-Konfiguration (Standard: /data/options.json)",
    )
    parser.add_argument("--once", action="store_true", help="Einmal ausführen und beenden")
    parser.add_argument(
        "--check", action="store_true", help="Konfiguration prüfen und ohne Backup beenden"
    )
    return parser


def _secret_values(config: AppConfig) -> tuple[str | None, ...]:
    return (config.db_password,)


def _safe_error(config: AppConfig, error: BaseException | str) -> str:
    return redact_text(error, _secret_values(config))


def _write_scheduler_error(
    config: AppConfig, runner: BackupRunner, error: BaseException
) -> None:
    """Persistiert Scheduler-eigene Fehler, ohne einen neuen Zielpfad anzulegen."""
    try:
        with runner._locked() as directory:
            store = StatusStore(directory)
            previous = store.read()
            alert_state = capture_alert_state(previous)
            payload = BackupRunner._previous_success_fields(previous)
            finished_at = datetime.now(timezone.utc)
            finished = finished_at.isoformat()
            payload.update(
                {
                    "state": "error",
                    "error": f"Scheduler: {_safe_error(config, error)}",
                    "last_attempt": finished,
                    "last_failure": finished,
                    "attempt_finished_at": finished,
                }
            )
            store.write(redact_value(payload, _secret_values(config)))
            record_backup_outcome(
                directory,
                alert_state,
                _secret_values(config),
                error=error,
                now=finished_at,
                detail_code=DETAIL_SCHEDULER_ERROR,
            )
    except Exception as status_error:
        LOG.error(
            "Scheduler-Fehlerstatus nicht schreibbar: %s",
            _safe_error(config, status_error),
        )


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        config = load_config(Path(args.config))
    except ConfigError as error:
        LOG.error("Konfigurationsfehler: %s", error)
        return 2
    except Exception as error:
        LOG.error("Konfiguration konnte nicht geladen werden: %s", error)
        return 2

    if args.check:
        print(json.dumps(config.safe_dict(), ensure_ascii=False, indent=2, sort_keys=True))
        return 0

    stop_event = threading.Event()

    def request_stop(signum: int, _frame: object) -> None:
        LOG.info("Signal %s empfangen, Backup/Scheduler wird beendet", signum)
        stop_event.set()

    # Vor beiden Ausführungsmodi installieren: auch --once muss abbrechbar sein.
    for signal_name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(signal_name, request_stop)

    runner = BackupRunner(config, cancel_event=stop_event)
    if args.once:
        try:
            result = runner.run()
        except BackupAlreadyRunning as error:
            LOG.info("%s", _safe_error(config, error))
            return 3
        except BackupCancelled as error:
            LOG.info("%s", _safe_error(config, error))
            return 0
        except BackupPostPublishError as error:
            LOG.error(
                "Backup veröffentlicht, aber Endprüfung fehlgeschlagen: %s",
                _safe_error(config, error),
            )
            return 4
        except BackupError as error:
            LOG.error("Backup fehlgeschlagen: %s", _safe_error(config, error))
            return 1
        if result.warnings or not result.status_written:
            LOG.warning(
                "Backup veröffentlicht, aber mit Warnungen: %s | %s",
                _safe_error(config, result.path),
                " | ".join(_safe_error(config, warning) for warning in result.warnings),
            )
            return 4
        LOG.info("Backup erfolgreich: %s", _safe_error(config, result.path))
        return 0

    try:
        Scheduler(config, runner, stop_event=stop_event).run_forever()
    except Exception as error:
        LOG.error("Scheduler beendet mit Fehler: %s", _safe_error(config, error))
        _write_scheduler_error(config, runner, error)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
