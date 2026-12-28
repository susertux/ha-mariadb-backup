from __future__ import annotations

import sys
import threading
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import Mock, call, patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.backup import BackupError, BackupPostPublishError, BackupResult  # noqa: E402
from app.config import AppConfig  # noqa: E402
from app.scheduler import DailySchedule, Scheduler  # noqa: E402


class SchedulerTests(unittest.TestCase):
    def test_next_run_uses_local_time_and_strictly_future(self) -> None:
        schedule = DailySchedule(4, 0, "Europe/Berlin")
        # 03:00 UTC ist im Januar 04:00 in Berlin.
        at_schedule = datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc)
        self.assertEqual(
            schedule.next_run(at_schedule),
            datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc),
        )
        before_schedule = datetime(2026, 1, 1, 2, 59, tzinfo=timezone.utc)
        self.assertEqual(
            schedule.next_run(before_schedule),
            datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc),
        )

    def test_nonexistent_dst_time_is_skipped(self) -> None:
        schedule = DailySchedule(2, 30, "Europe/Berlin")
        # Am 29.03.2026 fehlt 02:30 in Europa/Berlin.
        after = datetime(2026, 3, 28, 12, 0, tzinfo=timezone.utc)
        self.assertEqual(
            schedule.next_run(after),
            datetime(2026, 3, 30, 0, 30, tzinfo=timezone.utc),
        )

    def test_ambiguous_dst_time_uses_earlier_occurrence(self) -> None:
        schedule = DailySchedule(2, 30, "Europe/Berlin")
        after = datetime(2026, 10, 25, 0, 0, tzinfo=timezone.utc)
        self.assertEqual(
            schedule.next_run(after),
            datetime(2026, 10, 25, 0, 30, tzinfo=timezone.utc),
        )

    def test_failed_runs_are_retried_with_backoff(self) -> None:
        now = datetime(2026, 1, 1, tzinfo=timezone.utc)
        expected = BackupResult(
            path=Path("backup.sql.gz"),
            size_bytes=1,
            sha256="abc",
            started_at=now,
            finished_at=now,
        )
        config = AppConfig(
            db_password="test-secret",
            retry_attempts=3,
            retry_backoff_seconds=0,
        )
        runner = Mock()
        runner.run.side_effect = [
            BackupError("eins test-secret"),
            BackupError("zwei test-secret"),
            expected,
        ]
        scheduler = Scheduler(config, runner, stop_event=threading.Event())
        with self.assertLogs("app.scheduler", level="ERROR") as logs:
            self.assertIs(scheduler._run_backup(), expected)
        self.assertEqual(runner.run.call_count, 3)
        self.assertNotIn("test-secret", "\n".join(logs.output))
        self.assertIn("***", "\n".join(logs.output))

    def test_post_publish_error_is_not_retried(self) -> None:
        config = AppConfig(retry_attempts=3, retry_backoff_seconds=0)
        runner = Mock()
        runner.run.side_effect = BackupPostPublishError(
            "Endprüfung fehlgeschlagen",
            final_path=Path("final.sql.gz"),
            recovery_path=Path("recovery.sql.gz"),
        )
        scheduler = Scheduler(config, runner, stop_event=threading.Event())
        self.assertIsNone(scheduler._run_backup())
        self.assertEqual(runner.run.call_count, 1)

    def test_run_forever_records_actual_schedule_and_result(self) -> None:
        now = datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc)
        scheduled = datetime(2026, 1, 1, 4, 0, tzinfo=timezone.utc)
        due = datetime(2026, 1, 1, 3, 30, tzinfo=timezone.utc)
        result = BackupResult(
            path=Path("backup.sql.gz"),
            size_bytes=1,
            sha256="abc",
            started_at=due,
            finished_at=due,
        )
        stop_event = threading.Event()
        runner = Mock()
        runner.run.return_value = result
        runner.record_scheduled_result.side_effect = lambda *_: stop_event.set()
        scheduler = Scheduler(
            AppConfig(schedule="04:00", timezone="UTC", run_on_start=False),
            runner,
            stop_event=stop_event,
            clock=lambda: now,
        )
        with patch.object(scheduler, "_wait_until", return_value=due) as wait:
            scheduler.run_forever()
        runner.evaluate_missed_run.assert_called_once_with(now)
        self.assertEqual(
            runner.record_schedule.call_args_list,
            [call(scheduled), call(due)],
        )
        wait.assert_called_once_with(scheduled)
        runner.run.assert_called_once_with()
        runner.record_scheduled_result.assert_called_once_with(due, result)

    def test_startup_missed_check_does_not_trigger_catch_up(self) -> None:
        now = datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc)
        runner = Mock()
        scheduler = Scheduler(
            AppConfig(schedule="04:00", timezone="UTC", run_on_start=False),
            runner,
            stop_event=threading.Event(),
            clock=lambda: now,
        )
        with patch.object(scheduler, "_wait_until", return_value=None):
            scheduler.run_forever()
        runner.evaluate_missed_run.assert_called_once_with(now)
        runner.run.assert_not_called()
        runner.record_scheduled_result.assert_not_called()

    def test_wait_rechecks_after_clock_change(self) -> None:
        next_run = datetime(2026, 1, 1, 4, 0, tzinfo=timezone.utc)
        clock = Mock(
            side_effect=[
                datetime(2026, 1, 1, 3, 0, tzinfo=timezone.utc),
                datetime(2026, 1, 1, 4, 1, tzinfo=timezone.utc),
            ]
        )
        scheduler = Scheduler(
            AppConfig(), Mock(), stop_event=threading.Event(), clock=clock
        )
        with patch("app.scheduler.WAIT_RECHECK_SECONDS", 0.01):
            self.assertEqual(scheduler._wait_until(next_run), next_run)
        self.assertEqual(clock.call_count, 2)

    def test_wait_recalculates_earlier_run_after_clock_moves_backward(self) -> None:
        original_target = datetime(2026, 1, 2, 4, 0, tzinfo=timezone.utc)
        clock = Mock(
            side_effect=[
                datetime(2026, 1, 2, 3, 0, tzinfo=timezone.utc),
                datetime(2026, 1, 1, 2, 0, tzinfo=timezone.utc),
                datetime(2026, 1, 1, 4, 1, tzinfo=timezone.utc),
            ]
        )
        scheduler = Scheduler(
            AppConfig(schedule="04:00", timezone="UTC"),
            Mock(),
            stop_event=threading.Event(),
            clock=clock,
        )
        with patch("app.scheduler.WAIT_RECHECK_SECONDS", 0.01):
            self.assertEqual(
                scheduler._wait_until(original_target),
                datetime(2026, 1, 1, 4, 0, tzinfo=timezone.utc),
            )
        self.assertEqual(clock.call_count, 3)


if __name__ == "__main__":
    unittest.main()
