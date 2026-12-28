import json
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.alerting import (  # noqa: E402
    BACKUP_FAILURE,
    DETAIL_BACKUP_ERROR,
    DETAIL_BACKUP_RECOVERED,
    DETAIL_BACKUP_WARNING,
    DETAIL_MANUAL_REVIEW,
    DETAIL_MISSED_RUN,
    DETAIL_SCHEDULE_RECOVERED,
    DETAIL_STATUS_WARNING,
    MISSED_RUN,
    POST_PUBLISH,
    clean_detail,
    evaluate_missed_run,
    record_backup_outcome,
    record_schedule,
    record_scheduled_result,
)
from app.backup import BackupResult  # noqa: E402
from app.safefs import SafeDirectory  # noqa: E402
from app.status import StatusStore  # noqa: E402


class AlertingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.target = Path(self.tempdir.name) / "backups"
        self.target.mkdir()
        self.directory = SafeDirectory.open(self.target)
        self.store = StatusStore(self.directory)
        self.now = datetime(2026, 1, 1, 4, 0, tzinfo=timezone.utc)
        self.secrets = ("test-secret",)

    def tearDown(self) -> None:
        self.store.close()
        self.directory.close()
        self.tempdir.cleanup()

    def write_idle(self) -> None:
        self.store.write({"state": "idle"})

    def read(self) -> dict:
        return json.loads((self.target / "status.json").read_text(encoding="utf-8"))

    def result(self, **changes) -> BackupResult:
        values = {
            "path": Path("backup.sql.gz"),
            "size_bytes": 1,
            "sha256": "abc",
            "started_at": self.now,
            "finished_at": self.now,
        }
        values.update(changes)
        return BackupResult(**values)

    def record_error(self, error=None, **kwargs) -> bool:
        return record_backup_outcome(
            self.directory,
            self.read(),
            self.secrets,
            error=error or RuntimeError("roh test-secret\nZeile"),
            now=self.now,
            **kwargs,
        )

    def record_result(self, result: BackupResult) -> bool:
        return record_backup_outcome(
            self.directory,
            self.read(),
            self.secrets,
            result=result,
        )

    def test_failure_activates_once_without_raw_error_details(self) -> None:
        self.write_idle()
        with self.assertLogs("app.alerting", level="ERROR") as logs:
            self.assertTrue(self.record_error())
        self.assertFalse(self.record_error())
        status = self.read()
        self.assertEqual(status["alert_event_id"], 1)
        self.assertEqual(status["alerts"][BACKUP_FAILURE]["detail"], DETAIL_BACKUP_ERROR)
        self.assertEqual(status["alert_event"]["type"], "activated")
        exposed = json.dumps(status) + "\n".join(logs.output)
        self.assertNotIn("test-secret", exposed)
        self.assertNotIn("roh", exposed)
        self.assertNotIn("Zeile", exposed)

    def test_clean_result_recovers_failure_exactly_once(self) -> None:
        self.write_idle()
        self.record_error()
        self.assertTrue(self.record_result(self.result()))
        self.assertFalse(self.record_result(self.result()))
        status = self.read()
        self.assertEqual(status["alert_event_id"], 2)
        self.assertNotIn(BACKUP_FAILURE, status["alerts"])
        self.assertEqual(
            status["resolutions"][BACKUP_FAILURE]["detail"],
            DETAIL_BACKUP_RECOVERED,
        )
        self.assertEqual(status["alert_event"]["type"], "resolved")

    def test_retry_warning_keeps_existing_failure_active(self) -> None:
        self.write_idle()
        self.record_error()
        result = self.result(
            warnings=("Vorheriger Status unbrauchbar; Retention übersprungen",)
        )
        self.assertFalse(self.record_result(result))
        status = self.read()
        self.assertEqual(status["alert_event_id"], 1)
        self.assertEqual(status["alerts"][BACKUP_FAILURE]["detail"], DETAIL_BACKUP_ERROR)
        self.assertNotIn(BACKUP_FAILURE, status["resolutions"])

    def test_success_without_incident_writes_no_event(self) -> None:
        self.write_idle()
        self.assertFalse(self.record_result(self.result()))
        status = self.read()
        self.assertEqual(status.get("alert_event_id", 0), 0)
        self.assertEqual(status.get("alerts", {}), {})
        self.assertEqual(status.get("alert_event", {}), {})

    def test_warning_and_manual_results_are_distinguished(self) -> None:
        cases = (
            (
                "warning",
                self.result(warnings=("roh test-secret",)),
                BACKUP_FAILURE,
                DETAIL_BACKUP_WARNING,
            ),
            (
                "status",
                self.result(status_written=False),
                POST_PUBLISH,
                DETAIL_STATUS_WARNING,
            ),
            (
                "durability",
                self.result(durability="unknown"),
                POST_PUBLISH,
                DETAIL_MANUAL_REVIEW,
            ),
        )
        for name, result, kind, detail in cases:
            with self.subTest(name=name):
                self.write_idle()
                self.assertTrue(self.record_result(result))
                status = self.read()
                self.assertEqual(status["alerts"][kind]["detail"], detail)
                self.assertNotIn("test-secret", json.dumps(status["alerts"]))

    def test_post_publish_survives_later_clean_runs(self) -> None:
        self.write_idle()
        self.record_error(kind=POST_PUBLISH)
        self.assertFalse(self.record_result(self.result()))
        self.assertIn(POST_PUBLISH, self.read()["alerts"])
        self.record_error()
        self.assertTrue(self.record_result(self.result()))
        status = self.read()
        self.assertEqual(status["alert_event_id"], 3)
        self.assertIn(POST_PUBLISH, status["alerts"])
        self.assertNotIn(BACKUP_FAILURE, status["alerts"])
        self.assertIn(BACKUP_FAILURE, status["resolutions"])

    def test_missed_run_grace_and_restart_dedup(self) -> None:
        scheduled = self.now
        self.assertTrue(record_schedule(self.directory, self.secrets, scheduled))
        self.assertFalse(
            evaluate_missed_run(
                self.directory, self.secrets, scheduled + timedelta(minutes=10)
            )
        )
        with self.assertLogs("app.alerting", level="ERROR"):
            self.assertTrue(
                evaluate_missed_run(
                    self.directory, self.secrets, scheduled + timedelta(minutes=16)
                )
            )
        self.assertFalse(record_schedule(self.directory, self.secrets, scheduled))
        self.assertFalse(
            evaluate_missed_run(
                self.directory, self.secrets, scheduled + timedelta(minutes=17)
            )
        )
        status = self.read()
        self.assertEqual(status["state"], "idle")
        self.assertEqual(status["alert_event_id"], 1)
        self.assertEqual(status["alerts"][MISSED_RUN]["detail"], DETAIL_MISSED_RUN)
        self.assertEqual(
            status["alerts"][MISSED_RUN]["since"], scheduled.isoformat()
        )

    def test_scheduled_success_recovers_missed_run(self) -> None:
        first = self.now
        second = first + timedelta(days=1)
        record_schedule(self.directory, self.secrets, first)
        evaluate_missed_run(
            self.directory, self.secrets, first + timedelta(minutes=16)
        )
        record_schedule(self.directory, self.secrets, second)
        result = self.result(
            started_at=second, finished_at=second + timedelta(minutes=5)
        )
        self.assertTrue(
            record_scheduled_result(self.directory, self.secrets, second, result)
        )
        status = self.read()
        self.assertEqual(status["alert_event_id"], 2)
        self.assertEqual(status["last_scheduled_completion"], second.isoformat())
        self.assertNotIn(MISSED_RUN, status["alerts"])
        self.assertEqual(
            status["resolutions"][MISSED_RUN]["detail"],
            DETAIL_SCHEDULE_RECOVERED,
        )

    def test_unsuccessful_scheduled_result_does_not_recover_missed_run(self) -> None:
        scheduled = self.now
        record_schedule(self.directory, self.secrets, scheduled)
        evaluate_missed_run(
            self.directory, self.secrets, scheduled + timedelta(minutes=16)
        )
        record_scheduled_result(
            self.directory,
            self.secrets,
            scheduled,
            self.result(warnings=("Warnung",)),
        )
        status = self.read()
        self.assertEqual(status["alert_event_id"], 1)
        self.assertIn(MISSED_RUN, status["alerts"])
        self.assertEqual(status["last_scheduled_completion"], scheduled.isoformat())

    def test_corrupt_alert_status_is_quarantined_and_not_overwritten(self) -> None:
        path = self.target / "status.json"
        path.write_text(
            json.dumps({"state": "idle", "alert_event_id": "ungueltig"}),
            encoding="utf-8",
        )
        self.assertFalse(record_schedule(self.directory, self.secrets, self.now))
        self.assertFalse(path.exists())
        self.assertEqual(len(list(self.target.glob("status.corrupt-*.json"))), 1)

    def test_alert_write_failure_is_best_effort(self) -> None:
        self.write_idle()
        with patch.object(StatusStore, "write", side_effect=OSError("Disk")):
            self.assertFalse(self.record_error())
        self.assertEqual(self.read()["state"], "idle")

    def test_detail_allowlist_rejects_raw_text(self) -> None:
        with self.assertRaises(ValueError):
            clean_detail("roh test-secret\nZeile")


if __name__ == "__main__":
    unittest.main()
