from __future__ import annotations

import json
import sys
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.__main__ import main  # noqa: E402
from app.backup import (  # noqa: E402
    BackupAlreadyRunning,
    BackupPostPublishError,
    BackupResult,
)
from app.config import AppConfig  # noqa: E402


class MainTests(unittest.TestCase):
    def test_lock_skip_has_distinct_exit_code(self) -> None:
        config = AppConfig(db_password="test-secret")
        runner = Mock()
        runner.run.side_effect = BackupAlreadyRunning("belegt")
        with (
            patch("app.__main__.load_config", return_value=config),
            patch("app.__main__.BackupRunner", return_value=runner),
        ):
            self.assertEqual(main(["--once"]), 3)

    def test_published_warning_has_distinct_exit_code(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        result = BackupResult(
            path=Path("backup.sql.gz"),
            size_bytes=1,
            sha256="abc",
            started_at=now,
            finished_at=now,
            warnings=("Warnung",),
        )
        config = AppConfig(db_password="test-secret")
        runner = Mock()
        runner.run.return_value = result
        with (
            patch("app.__main__.load_config", return_value=config),
            patch("app.__main__.BackupRunner", return_value=runner),
        ):
            self.assertEqual(main(["--once"]), 4)

    def test_post_publish_error_has_exit_code_four(self) -> None:
        config = AppConfig(db_password="test-secret")
        runner = Mock()
        runner.run.side_effect = BackupPostPublishError(
            "Endprüfung fehlgeschlagen",
            final_path=Path("/tmp/final.sql.gz"),
            recovery_path=Path("/tmp/recovery.sql.gz"),
        )
        with (
            patch("app.__main__.load_config", return_value=config),
            patch("app.__main__.BackupRunner", return_value=runner),
        ):
            self.assertEqual(main(["--once"]), 4)

    def test_single_run_requires_once_flag(self) -> None:
        config = AppConfig(db_password="test-secret")
        runner = Mock()
        with (
            patch("app.__main__.load_config", return_value=config),
            patch("app.__main__.BackupRunner", return_value=runner),
            patch("app.__main__.Scheduler") as scheduler_class,
        ):
            scheduler_class.return_value.run_forever.return_value = None
            self.assertEqual(main([]), 0)
        runner.run.assert_not_called()
        scheduler_class.return_value.run_forever.assert_called_once_with()

    def test_scheduler_error_is_persisted_without_secret(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "backups"
            target.mkdir()
            config = AppConfig(db_password="test-secret", target_dir=target)
            with (
                patch("app.__main__.load_config", return_value=config),
                patch("app.__main__.Scheduler") as scheduler_class,
            ):
                scheduler_class.return_value.run_forever.side_effect = RuntimeError(
                    "Uhrfehler mit test-secret"
                )
                with self.assertLogs("app.__main__", level="ERROR") as logs:
                    self.assertEqual(main([]), 1)
            status = json.loads((target / "status.json").read_text(encoding="utf-8"))
            self.assertEqual(status["state"], "error")
            self.assertEqual(status["alert_event_id"], 1)
            self.assertEqual(
                status["alerts"]["backup_failure"]["detail"], "scheduler_error"
            )
            self.assertIn("Scheduler", status["error"])
            self.assertNotIn("test-secret", status["error"])
            self.assertNotIn("test-secret", "\n".join(logs.output))
            self.assertIn("***", "\n".join(logs.output))


if __name__ == "__main__":
    unittest.main()
