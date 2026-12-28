from __future__ import annotations

import fcntl
import gzip
import hashlib
import json
import os
import subprocess
import sys
import tempfile
import threading
import time
import unittest
import zlib
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.backup import (  # noqa: E402
    BackupAlreadyRunning,
    BackupCancelled,
    BackupError,
    BackupPostPublishError,
    BackupRunner,
)
from app.config import config_from_mapping  # noqa: E402
from app.safefs import SafeDirectory  # noqa: E402
from app.status import StatusStore  # noqa: E402

FAKE_DUMP = PROJECT_ROOT / "scripts" / "fake-mariadb-dump.py"
FAKE_MARIADB = PROJECT_ROOT / "scripts" / "fake-mariadb.py"


class BackupTests(unittest.TestCase):
    def setUp(self) -> None:
        self.old_environ = os.environ.copy()
        for key in list(os.environ):
            if key.startswith(("FAKE_DUMP_", "HA_MARIADB_BACKUP_")):
                del os.environ[key]
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.target = self.root / "backups"
        self.now = datetime(2026, 6, 15, 12, 0, tzinfo=timezone.utc)
        self.config = self.make_config()

    def tearDown(self) -> None:
        self.tempdir.cleanup()
        os.environ.clear()
        os.environ.update(self.old_environ)

    def make_config(self, **changes):
        changes = dict(changes)
        data_password = changes.pop("db_password", "test-secret")
        secret_dir = self.root / "secrets"
        secret_dir.mkdir(mode=0o700, exist_ok=True)
        data_file = secret_dir / "data.password"
        data_file.write_text(data_password, encoding="utf-8")
        data_file.chmod(0o600)
        values = {
            "db_host": "db.internal",
            "db_port": 3306,
            "db_name": "homeassistant",
            "db_user": "backup",
            "db_password_file": str(data_file),
            "schedule": "04:00",
            "timezone": "Europe/Berlin",
            "target_dir": str(self.target),
            "retention_days": 14,
            "gzip_level": 6,
            "dump_timeout_seconds": 30,
            "run_on_start": False,
        }
        values.update(changes)
        environ = {
            "HA_MARIADB_BACKUP_DUMP_BINARY": str(FAKE_DUMP),
            "HA_MARIADB_BACKUP_MARIADB_BINARY": str(FAKE_MARIADB),
        }
        return config_from_mapping(values, allowed_roots=(self.root,), environ=environ)

    def runner(self, config=None, **kwargs):
        return BackupRunner(
            config or self.config, clock=kwargs.pop("clock", lambda: self.now), **kwargs
        )

    def gzip_members(self, path: Path) -> list[bytes]:
        remaining = path.read_bytes()
        members: list[bytes] = []
        while remaining:
            decoder = zlib.decompressobj(wbits=31)
            payload = decoder.decompress(remaining) + decoder.flush()
            self.assertTrue(decoder.eof)
            members.append(payload)
            remaining = decoder.unused_data
        return members

    def seed_previous_success(self, path: Path) -> None:
        self.target.mkdir(parents=True, exist_ok=True)
        status = {
            "state": "success",
            "last_file": path.name,
            "last_name": path.name,
            "last_path": str(path),
            "last_size_bytes": path.stat().st_size,
            "last_sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
            "last_success": self.now.isoformat(),
            "last_finished_at": self.now.isoformat(),
            "duration_seconds": 1.0,
            "warnings": [],
            "durability": "fsynced",
        }
        (self.target / "status.json").write_text(json.dumps(status), encoding="utf-8")

    def test_successful_dump_is_gzip_verified_and_has_status(self) -> None:
        result = self.runner().run()
        self.assertTrue(result.path.is_file())
        self.assertEqual(result.path.parent, self.target)
        with gzip.open(result.path, "rt", encoding="utf-8") as handle:
            sql = handle.read()
        self.assertIn("ausschließlich simulierte Testdaten", sql)
        digest = hashlib.sha256(result.path.read_bytes()).hexdigest()
        self.assertEqual(result.sha256, digest)
        status = json.loads((self.target / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "success")
        self.assertEqual(status["last_file"], result.path.name)
        self.assertEqual(status["last_path"], str(result.path))
        self.assertEqual(status["last_sha256"], digest)
        self.assertEqual(status["backup_scope"], "tables-views-data")
        self.assertEqual(status["excluded_objects"], ["events", "routines", "triggers"])
        self.assertNotIn("test-secret", json.dumps(status))
        self.assertEqual(list(self.target.glob(".dump-*")), [])

    def test_first_run_with_idle_status_has_no_warning_or_alert(self) -> None:
        self.target.mkdir()
        store = StatusStore(self.target)
        store.write({"state": "idle"})
        store.close()

        result = self.runner().run()

        self.assertEqual(result.warnings, ())
        status = json.loads((self.target / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "success")
        self.assertEqual(status.get("alerts", {}), {})
        self.assertEqual(list(self.target.glob("status.corrupt-*.json")), [])

    def test_failed_dump_preserves_previous_success_and_leaves_no_new_file(self) -> None:
        first = self.runner().run()
        first_status = json.loads((self.target / "status.json").read_text(encoding="utf-8"))
        later = self.now + timedelta(minutes=5)
        with patch.dict(os.environ, {"FAKE_DUMP_FAIL": "1"}):
            with self.assertRaises(BackupError):
                self.runner(clock=lambda: later).run()
        self.assertTrue(first.path.is_file())
        self.assertEqual(list(self.target.glob("*.sql.gz")), [first.path])
        status = json.loads((self.target / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["last_success"], first_status["last_success"])
        self.assertEqual(status["last_file"], first.path.name)
        self.assertNotIn("test-secret", status["error"])

    def test_empty_dump_is_rejected(self) -> None:
        config = replace(self.config, dump_binary="/bin/true")
        with self.assertRaisesRegex(BackupError, "keine SQL-Daten"):
            self.runner(config).run()
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])
        status = json.loads((self.target / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")

    def test_timeout_is_reported_and_temporary_file_is_removed(self) -> None:
        config = self.make_config(dump_timeout_seconds=1)
        with patch.dict(os.environ, {"FAKE_DUMP_SLEEP": "5"}):
            with self.assertRaisesRegex(BackupError, "Sekunden"):
                self.runner(config).run()
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])
        self.assertEqual(list(self.target.glob(".dump-*")), [])

    def test_dump_grandchild_is_killed_on_timeout(self) -> None:
        config = self.make_config(dump_timeout_seconds=1)
        pid_file = self.root / "dump-grandchild.pid"
        with patch.dict(
            os.environ,
            {
                "FAKE_DUMP_GRANDCHILD": "1",
                "FAKE_DUMP_GRANDCHILD_PID_FILE": str(pid_file),
            },
        ):
            started = time.monotonic()
            with self.assertRaisesRegex(BackupError, "Sekunden"):
                self.runner(config).run()
            self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(pid_file.exists())
        pid = int(pid_file.read_text())
        deadline = time.monotonic() + 2
        while time.monotonic() < deadline:
            try:
                state = Path(f"/proc/{pid}/stat").read_text().rsplit(")", 1)[1].split()[0]
            except (FileNotFoundError, ProcessLookupError):
                state = "missing"
            if state in {"missing", "Z", "X"}:
                break
            time.sleep(0.05)
        self.assertIn(state, {"missing", "Z", "X"})
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])
        self.assertEqual(list(self.target.glob(".dump-*")), [])

    def test_query_overflow_aborts_before_dump(self) -> None:
        dump_argv = self.root / "should-not-exist.txt"
        with (
            patch("app.backup.MAX_QUERY_BYTES", 1024),
            patch.dict(
                os.environ,
                {
                    "FAKE_MARIADB_FLOOD_BYTES": "4096",
                    "FAKE_DUMP_ARGV_FILE": str(dump_argv),
                },
            ),
        ):
            with self.assertRaisesRegex(BackupError, "Ausgabe-Limit"):
                self.runner().run()
        self.assertFalse(dump_argv.exists())
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_memfds_are_closed_after_dump_error(self) -> None:
        created: list[int] = []
        closed: set[int] = set()
        real_memfd_create = os.memfd_create
        real_close = os.close

        def tracking_memfd(name, flags):
            descriptor = real_memfd_create(name, flags)
            created.append(descriptor)
            return descriptor

        def tracking_close(descriptor):
            if descriptor in created:
                closed.add(descriptor)
            return real_close(descriptor)

        with (
            patch("app.backup.os.memfd_create", new=tracking_memfd),
            patch("app.backup.os.close", new=tracking_close),
            patch.dict(os.environ, {"FAKE_DUMP_FAIL": "1"}),
        ):
            with self.assertRaises(BackupError) as caught:
                self.runner().run()
        self.assertEqual(len(created), 1, str(caught.exception))
        self.assertEqual(set(created), closed)

    def test_lock_prevents_concurrent_run(self) -> None:
        self.target.mkdir(parents=True)
        lock_path = self.target / ".backup.lock"
        with lock_path.open("a+") as handle:
            fcntl.flock(handle.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
            with self.assertRaises(BackupAlreadyRunning):
                self.runner().run()
            fcntl.flock(handle.fileno(), fcntl.LOCK_UN)
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_missing_status_never_deletes_existing_backups(self) -> None:
        self.target.mkdir(parents=True)
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        old.write_bytes(b"old")
        expired = self.now.timestamp() - 100 * 86400
        os.utime(old, (expired, expired))
        result = self.runner().run()
        self.assertTrue(old.exists())
        self.assertEqual(result.deleted_files, ())

    def test_conflicting_identity_fields_never_delete_backups(self) -> None:
        self.target.mkdir(parents=True)
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        previous = self.target / "homeassistant-20000102-000000-000000.sql.gz"
        for path in (old, previous):
            path.write_bytes(b"old")
            expired = self.now.timestamp() - 100 * 86400
            os.utime(path, (expired, expired))
        self.seed_previous_success(previous)
        status_path = self.target / "status.json"
        status = json.loads(status_path.read_text(encoding="utf-8"))
        status["last_name"] = "conflicting.sql.gz"
        status_path.write_text(json.dumps(status), encoding="utf-8")
        result = self.runner().run()
        self.assertTrue(old.exists())
        self.assertTrue(previous.exists())
        self.assertEqual(result.deleted_files, ())
        self.assertTrue(any("Vorheriger Status" in warning for warning in result.warnings))

    def test_retention_deletes_only_old_matching_files(self) -> None:
        self.target.mkdir(parents=True)
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        recent = self.target / "homeassistant-20990101-000000-000000.sql.gz"
        previous = self.target / "homeassistant-20261227-000000-000000.sql.gz"
        unrelated = self.target / "keep-me.txt"
        for path in (old, recent, previous, unrelated):
            path.write_bytes(b"test")
        old_time = self.now.timestamp() - 30 * 86400
        recent_time = self.now.timestamp() - 86400
        os.utime(old, (old_time, old_time))
        os.utime(recent, (recent_time, recent_time))
        self.seed_previous_success(previous)
        result = self.runner().run()
        self.assertFalse(old.exists())
        self.assertTrue(recent.exists())
        self.assertTrue(previous.exists())
        self.assertTrue(unrelated.exists())
        self.assertTrue(result.path.exists())
        self.assertIn(old.name, result.deleted_files)

    def test_retention_preserves_newest_previous_when_it_is_expired(self) -> None:
        self.target.mkdir(parents=True)
        previous = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        previous.write_bytes(b"previous recovery point")
        expired = self.now.timestamp() - 100 * 86400
        os.utime(previous, (expired, expired))
        self.seed_previous_success(previous)
        result = self.runner().run()
        self.assertTrue(previous.exists())
        self.assertTrue(result.path.exists())
        self.assertNotIn(previous.name, result.deleted_files)

    def test_retention_zero_disables_deletion(self) -> None:
        self.target.mkdir(parents=True)
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        old.write_bytes(b"keep")
        expired = self.now.timestamp() - 100 * 86400
        os.utime(old, (expired, expired))
        self.seed_previous_success(old)
        result = self.runner(replace(self.config, retention_days=0)).run()
        self.assertTrue(old.exists())
        self.assertEqual(result.deleted_files, ())

    def test_filename_collision_never_overwrites_existing_file(self) -> None:
        self.target.mkdir(parents=True)
        collision = self.target / "collision.sql.gz"
        collision.write_bytes(b"original recovery point")
        runner = self.runner()
        with patch.object(runner, "_final_name", return_value=collision.name):
            with self.assertRaisesRegex(BackupError, "nichts überschrieben"):
                runner.run()
        self.assertEqual(collision.read_bytes(), b"original recovery point")
        self.assertEqual(list(self.target.glob(".dump-*")), [])

    def test_status_failure_after_publish_skips_retention(self) -> None:
        self.target.mkdir(parents=True)
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        newest = self.target / "homeassistant-20000102-000000-000000.sql.gz"
        for path in (old, newest):
            path.write_bytes(b"old")
            expired = self.now.timestamp() - 100 * 86400
            os.utime(path, (expired, expired))
        self.seed_previous_success(newest)
        original_write = StatusStore.write

        def fail_success(store, status):
            if status.get("state") == "success":
                raise OSError("simulierter Statusfehler")
            return original_write(store, status)

        with patch.object(StatusStore, "write", new=fail_success):
            result = self.runner().run()
        self.assertTrue(result.path.exists())
        self.assertTrue(old.exists())
        self.assertTrue(newest.exists())
        self.assertEqual(result.deleted_files, ())
        self.assertFalse(result.status_written)
        self.assertTrue(any("Status" in warning for warning in result.warnings))

    def test_alert_sink_failure_does_not_change_backup_outcome(self) -> None:
        with (
            patch(
                "app.backup.record_backup_outcome",
                side_effect=OSError("Alert test-secret"),
            ),
            self.assertLogs("app.backup", level="WARNING") as logs,
        ):
            result = self.runner().run()
        self.assertTrue(result.status_written)
        self.assertEqual(result.warnings, ())
        self.assertTrue(result.path.is_file())

        with (
            patch.dict(os.environ, {"FAKE_DUMP_FAIL": "1"}),
            patch(
                "app.backup.record_backup_outcome",
                side_effect=OSError("Alert test-secret"),
            ),
            self.assertLogs("app.backup", level="WARNING") as failure_logs,
        ):
            with self.assertRaises(BackupError):
                self.runner(clock=lambda: self.now + timedelta(minutes=5)).run()
        status = json.loads((self.target / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        exposed = "\n".join(logs.output + failure_logs.output)
        self.assertNotIn("test-secret", exposed)

    def test_fsync_failure_after_publish_is_warning_and_skips_retention(self) -> None:
        self.target.mkdir(parents=True)
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        old.write_bytes(b"old")
        expired = self.now.timestamp() - 100 * 86400
        os.utime(old, (expired, expired))
        self.seed_previous_success(old)
        original_fsync = SafeDirectory.fsync
        calls = 0

        def fail_second_directory_fsync(directory):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise OSError("simulierter fsync-Fehler")
            return original_fsync(directory)

        with patch.object(SafeDirectory, "fsync", new=fail_second_directory_fsync):
            result = self.runner().run()
        self.assertTrue(result.path.exists())
        self.assertTrue(old.exists())
        self.assertEqual(result.durability, "unknown")
        self.assertEqual(result.deleted_files, ())
        self.assertTrue(any("fsync" in warning for warning in result.warnings))

    def test_retention_unlink_failure_is_contained(self) -> None:
        self.target.mkdir(parents=True)
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        newest = self.target / "homeassistant-20000102-000000-000000.sql.gz"
        previous = self.target / "homeassistant-20261227-000000-000000.sql.gz"
        for path in (old, newest, previous):
            path.write_bytes(b"old")
            expired = self.now.timestamp() - 100 * 86400
            os.utime(path, (expired, expired))
        self.seed_previous_success(previous)
        original_unlink = SafeDirectory.unlink

        def fail_old_unlink(directory, name, **kwargs):
            if name == old.name:
                raise OSError("simulierter Löschfehler")
            return original_unlink(directory, name, **kwargs)

        with patch.object(SafeDirectory, "unlink", new=fail_old_unlink):
            result = self.runner().run()
        self.assertTrue(result.path.exists())
        self.assertTrue(old.exists())
        self.assertTrue(any("Löschfehler" in warning for warning in result.warnings))

    def test_unexpected_retention_error_is_contained_after_publish(self) -> None:
        self.target.mkdir(parents=True)
        previous = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        previous.write_bytes(b"previous")
        self.seed_previous_success(previous)
        runner = self.runner()
        with patch.object(
            runner, "_apply_retention", side_effect=RuntimeError("simulierter Abbruch")
        ):
            result = runner.run()
        self.assertTrue(result.path.exists())
        self.assertTrue(result.status_written)
        self.assertTrue(any("Retention unerwartet" in warning for warning in result.warnings))

    def test_dump_warning_on_exit_zero_is_reported(self) -> None:
        with patch.dict(os.environ, {"FAKE_DUMP_WARN": "1"}):
            result = self.runner().run()
        self.assertTrue(result.path.exists())
        self.assertTrue(any("trotz Exit 0" in warning for warning in result.warnings))

    def test_secret_substring_preserves_status_and_alert_codes(self) -> None:
        for fragment in ("failure", "warning"):
            with self.subTest(fragment=fragment):
                self.target = self.root / f"backups-{fragment}"
                config = self.make_config(db_password=fragment)
                with patch.dict(os.environ, {"FAKE_DUMP_STDERR": fragment}):
                    result = self.runner(config).run()

                self.assertTrue(any("***" in warning for warning in result.warnings))
                status = json.loads(
                    (self.target / "status.json").read_text(encoding="utf-8")
                )
                self.assertEqual(status["state"], "success")
                self.assertEqual(status["last_file"], result.path.name)
                self.assertEqual(status["last_path"], str(result.path))
                self.assertNotIn(fragment, "\n".join(status["warnings"]))
                self.assertEqual(
                    status["alerts"]["backup_failure"]["detail"], "backup_warning"
                )
                self.assertEqual(status["alert_event"]["kind"], "backup_failure")
                self.assertEqual(status["alert_event"]["detail"], "backup_warning")

                store = StatusStore(self.target)
                read = store.read_with_state()
                store.close()
                self.assertTrue(read.usable)
                self.assertEqual(list(self.target.glob("status.corrupt-*.json")), [])

    def test_secret_is_redacted_in_warnings_and_status(self) -> None:
        with patch.dict(os.environ, {"FAKE_DUMP_STDERR": "test-secret"}):
            result = self.runner().run()
        exposed = "\n".join(result.warnings) + (self.target / "status.json").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("test-secret", exposed)
        self.assertIn("***", exposed)

    def test_secret_is_redacted_in_errors_and_status(self) -> None:
        with patch.dict(
            os.environ,
            {"FAKE_DUMP_STDERR": "test-secret", "FAKE_DUMP_FAIL": "1"},
        ):
            with self.assertRaises(BackupError) as caught:
                self.runner().run()
        exposed = str(caught.exception) + (self.target / "status.json").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("test-secret", exposed)
        self.assertIn("***", exposed)

    def test_client_config_memfd_is_private_and_password_is_not_in_argv(self) -> None:
        runner = self.runner()
        self.target.mkdir(parents=True, exist_ok=True)
        with runner._client_config_fd(
            self.config.db_user, self.config.db_password
        ) as client:
            self.assertTrue(client.argument.startswith("/proc/self/fd/"))
            self.assertEqual(os.fstat(client.descriptor).st_mode & 0o777, 0o600)
            self.assertIn(
                "test-secret", Path(client.argument).read_text(encoding="utf-8")
            )
            descriptor = client.descriptor
        with self.assertRaises(OSError):
            os.fstat(descriptor)
        captured = self.root / "argv.txt"
        with patch.dict(os.environ, {"FAKE_DUMP_ARGV_FILE": str(captured)}):
            runner.run()
        arguments = captured.read_text(encoding="utf-8")
        self.assertNotIn("test-secret", arguments)
        self.assertIn("/proc/self/fd/", arguments)
        self.assertEqual(list(self.root.rglob("*.cnf")), [])

    def test_client_config_escapes_option_file_special_characters(self) -> None:
        config = self.make_config(db_password='a"b\\c#; $')
        rendered = self.runner(config)._client_config()
        self.assertIn('password="a\\"b\\\\c#; $"', rendered)
        self.assertNotIn("\n\n", rendered)

    def test_cancel_before_publication_leaves_no_final_file(self) -> None:
        cancel = threading.Event()
        runner = self.runner(cancel_event=cancel)
        original_verify = runner._verify_and_hash

        def verify_then_cancel(descriptor):
            result = original_verify(descriptor)
            cancel.set()
            return result

        with patch.object(runner, "_verify_and_hash", side_effect=verify_then_cancel):
            with self.assertRaises(BackupCancelled):
                runner.run()
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_active_dump_is_cancelled_by_stop_event(self) -> None:
        cancel = threading.Event()
        captured = self.root / "cancel-argv.txt"
        errors: list[BaseException] = []
        runner = self.runner(cancel_event=cancel)

        def run() -> None:
            try:
                runner.run()
            except BaseException as error:
                errors.append(error)

        with patch.dict(
            os.environ,
            {"FAKE_DUMP_SLEEP": "30", "FAKE_DUMP_ARGV_FILE": str(captured)},
        ):
            thread = threading.Thread(target=run)
            thread.start()
            deadline = time.monotonic() + 5
            while not captured.exists() and time.monotonic() < deadline:
                time.sleep(0.05)
            self.assertTrue(captured.exists(), "Fake-Dump wurde nicht gestartet")
            cancel.set()
            thread.join(timeout=5)
        self.assertFalse(thread.is_alive())
        self.assertEqual(len(errors), 1)
        self.assertIsInstance(errors[0], BackupCancelled)

    def test_final_verification_failure_preserves_recovery_on_next_failure(self) -> None:
        runner = self.runner()
        original_stat = SafeDirectory.stat
        triggered = False

        def remove_final_before_stat(directory, name):
            nonlocal triggered
            if (
                not triggered
                and name.startswith("homeassistant-")
                and name.endswith(".sql.gz")
            ):
                triggered = True
                os.unlink(name, dir_fd=directory.fd)
            return original_stat(directory, name)

        with patch.object(SafeDirectory, "stat", new=remove_final_before_stat):
            with self.assertRaises(BackupPostPublishError) as caught:
                runner.run()
        recovery = caught.exception.recovery_path
        self.assertIsNotNone(recovery)
        assert recovery is not None
        self.assertTrue(recovery.is_file())
        recovery_bytes = recovery.read_bytes()
        status = json.loads((self.target / "status.json").read_text(encoding="utf-8"))
        self.assertEqual(status["state"], "error")
        self.assertEqual(status["recovery_file"], str(recovery))
        self.assertEqual(
            status["alerts"]["post_publish"]["detail"], "manual_review_required"
        )
        self.assertNotEqual(status.get("last_file"), caught.exception.final_path.name)

        with patch.dict(os.environ, {"FAKE_DUMP_FAIL": "1"}):
            with self.assertRaises(BackupError):
                self.runner().run()
        self.assertTrue(recovery.is_file())
        self.assertEqual(recovery.read_bytes(), recovery_bytes)
        followup_status = json.loads(
            (self.target / "status.json").read_text(encoding="utf-8")
        )
        self.assertEqual(followup_status["recovery_file"], str(recovery))
        self.assertIn("post_publish", followup_status["alerts"])

        self.runner(clock=lambda: self.now + timedelta(minutes=10)).run()
        clean_status = json.loads(
            (self.target / "status.json").read_text(encoding="utf-8")
        )
        self.assertEqual(clean_status["state"], "success")
        self.assertIn("post_publish", clean_status["alerts"])
        self.assertEqual(
            clean_status["post_publish_path"], str(caught.exception.final_path)
        )
        self.assertEqual(clean_status["recovery_file"], str(recovery))

    def test_unusable_previous_status_skips_retention(self) -> None:
        self.target.mkdir(parents=True)
        (self.target / "status.json").write_text("not json", encoding="utf-8")
        old = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        newest = self.target / "homeassistant-20000102-000000-000000.sql.gz"
        for path in (old, newest):
            path.write_bytes(b"old")
            expired = self.now.timestamp() - 100 * 86400
            os.utime(path, (expired, expired))
        result = self.runner().run()
        self.assertTrue(result.path.exists())
        self.assertTrue(old.exists())
        self.assertTrue(newest.exists())
        self.assertTrue(any("Vorheriger Status" in warning for warning in result.warnings))
        self.assertEqual(len(list(self.target.glob("status.corrupt-*.json"))), 1)

    def test_missing_status_fields_skip_retention(self) -> None:
        for index, status_value in enumerate(({}, {"state": "success"})):
            with self.subTest(status=status_value):
                target = self.root / f"status-case-{index}"
                target.mkdir()
                (target / "status.json").write_text(
                    json.dumps(status_value), encoding="utf-8"
                )
                old = target / "homeassistant-20000101-000000-000000.sql.gz"
                newest = target / "homeassistant-20000102-000000-000000.sql.gz"
                for path in (old, newest):
                    path.write_bytes(b"old")
                    expired = self.now.timestamp() - 100 * 86400
                    os.utime(path, (expired, expired))
                result = self.runner(self.make_config(target_dir=str(target))).run()
                self.assertTrue(result.path.exists())
                self.assertTrue(old.exists())
                self.assertTrue(newest.exists())
                self.assertTrue(
                    any("Vorheriger Status" in warning for warning in result.warnings)
                )

    def test_cancel_before_run_preserves_stale_tempfile(self) -> None:
        self.target.mkdir(parents=True)
        stale = self.target / ".dump-stale.sql.gz.tmp"
        stale.write_bytes("mögliche Recovery".encode())
        cancel = threading.Event()
        cancel.set()
        with self.assertRaises(BackupCancelled):
            self.runner(cancel_event=cancel).run()
        self.assertEqual(stale.read_bytes(), "mögliche Recovery".encode())

    def test_cancel_during_retention_stops_further_unlinks(self) -> None:
        self.target.mkdir(parents=True)
        oldest = self.target / "homeassistant-20000101-000000-000000.sql.gz"
        middle = self.target / "homeassistant-20000102-000000-000000.sql.gz"
        newest = self.target / "homeassistant-20000103-000000-000000.sql.gz"
        previous = self.target / "homeassistant-20261227-000000-000000.sql.gz"
        previous.write_bytes(b"previous")
        for path, days in ((oldest, 100), (middle, 90), (newest, 80)):
            path.write_bytes(b"old")
            expired = self.now.timestamp() - days * 86400
            os.utime(path, (expired, expired))
        self.seed_previous_success(previous)
        cancel = threading.Event()
        original_unlink = SafeDirectory.unlink
        deleted = []

        def unlink_then_cancel(directory, name, **kwargs):
            result = original_unlink(directory, name, **kwargs)
            if name in {oldest.name, middle.name}:
                deleted.append(name)
                cancel.set()
            return result

        with patch.object(SafeDirectory, "unlink", new=unlink_then_cancel):
            result = self.runner(cancel_event=cancel).run()
        self.assertEqual(deleted, [middle.name])
        self.assertTrue(oldest.exists())
        self.assertFalse(middle.exists())
        self.assertTrue(newest.exists())
        self.assertTrue(result.path.exists())
        self.assertTrue(any("Stoppsignal" in warning for warning in result.warnings))

    def test_fsync_after_process_exit_does_not_trigger_timeout(self) -> None:
        config = self.make_config(dump_timeout_seconds=1)
        real_fsync = os.fsync

        def slow_temp_fsync(descriptor):
            try:
                path = os.readlink(f"/proc/self/fd/{descriptor}")
            except OSError:
                path = ""
            if ".dump-" in path:
                time.sleep(2)
            return real_fsync(descriptor)

        with patch("app.backup.os.fsync", new=slow_temp_fsync):
            result = self.runner(config).run()
        self.assertTrue(result.path.exists())
        self.assertEqual(result.durability, "fsynced")

    def test_split_format_has_single_client_and_explicit_scope(self) -> None:
        dump_argv = self.root / "dump-argv.txt"
        query_argv = self.root / "query-argv.txt"
        with patch.dict(
            os.environ,
            {
                "FAKE_DUMP_ARGV_FILE": str(dump_argv),
                "FAKE_DUMP_SANDBOX": "1",
                "FAKE_MARIADB_ARGV_FILE": str(query_argv),
            },
        ):
            result = self.runner().run()
        with gzip.open(result.path, "rt", encoding="utf-8") as handle:
            sql = handle.read()
        members = self.gzip_members(result.path)
        self.assertEqual(len(members), 3)
        data_member, ddl_member, manifest_member = members
        self.assertIn(b"-- MariaDB Backup:", data_member)
        self.assertNotIn(b"-- HA MariaDB Backup:", data_member)
        self.assertIn(b"CREATE VIEW `backup_view`", data_member)
        self.assertNotIn(b"HA_MARIADB_BACKUP_SECTION=manifest", data_member)
        self.assertIn(b"Scope: tables-views-data", ddl_member)
        self.assertIn(b"excluded objects: events, routines, triggers", ddl_member)
        self.assertNotIn(b"TRIGGER `trigger_one`", ddl_member)
        self.assertTrue(manifest_member.startswith(b"-- HA_MARIADB_BACKUP_SECTION=manifest\n"))
        manifest = json.loads(
            manifest_member.split(b"-- HA_MARIADB_BACKUP_MANIFEST=", 1)[1]
        )
        self.assertEqual(manifest["format"], "split-v2")
        self.assertEqual(manifest["scope"], "tables-views-data")
        self.assertEqual(manifest["excluded_objects"], ["events", "routines", "triggers"])
        self.assertEqual(manifest["objects"], {})
        self.assertEqual(result.format_version, "split-v2")
        self.assertEqual(result.scope, "tables-views-data")
        self.assertEqual(result.excluded_objects, ("events", "routines", "triggers"))
        self.assertEqual(result.object_counts, ())
        self.assertTrue(sql.startswith("/*!999999\\- enable the sandbox mode */"))
        self.assertEqual(sql.count("enable the sandbox mode"), 1)
        self.assertIn("HA_MARIADB_BACKUP_SECTION=ddl", sql)
        self.assertIn("HA_MARIADB_BACKUP_SECTION=manifest", sql)
        self.assertIn("CREATE VIEW `backup_view`", sql)
        self.assertNotIn("TRIGGER `trigger_one`", sql)
        self.assertNotIn("PROCEDURE `procedure_one`", sql)
        self.assertNotIn("EVENT `event_one`", sql)
        dump_arguments = dump_argv.read_text(encoding="utf-8")
        self.assertEqual(dump_arguments.count("---"), 1)
        self.assertIn("--skip-triggers", dump_arguments)
        self.assertIn("--skip-routines", dump_arguments)
        self.assertIn("--skip-events", dump_arguments)
        self.assertNotIn("--no-data", dump_arguments)
        self.assertNotIn("test-secret", dump_arguments)
        self.assertNotIn("test-secret", query_argv.read_text(encoding="utf-8"))

        # Negativkontrolle: Der Fake kann die Objekte tatsächlich ausgeben.
        control = subprocess.run(
            [sys.executable, str(FAKE_DUMP), "--databases", "homeassistant"],
            check=True,
            capture_output=True,
            text=True,
        ).stdout
        self.assertIn("CREATE VIEW `backup_view`", control)
        self.assertIn("TRIGGER `trigger_one`", control)
        self.assertIn("PROCEDURE `procedure_one`", control)
        self.assertIn("EVENT `event_one`", control)

    def test_missing_data_grants_abort_before_dump_process(self) -> None:
        dump_argv = self.root / "should-not-exist.txt"
        with patch.dict(
            os.environ,
            {"FAKE_MARIADB_GRANTS_MODE": "missing", "FAKE_DUMP_ARGV_FILE": str(dump_argv)},
        ):
            with self.assertRaisesRegex(BackupError, "rechte"):
                self.runner().run()
        self.assertFalse(dump_argv.exists())
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_role_grant_is_rejected_before_dump(self) -> None:
        dump_argv = self.root / "should-not-exist.txt"
        with patch.dict(
            os.environ,
            {"FAKE_MARIADB_GRANTS_MODE": "role", "FAKE_DUMP_ARGV_FILE": str(dump_argv)},
        ):
            with self.assertRaisesRegex(BackupError, "rollenbasierte Grants"):
                self.runner().run()
        self.assertFalse(dump_argv.exists())
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_active_role_is_rejected_before_dump(self) -> None:
        dump_argv = self.root / "should-not-exist.txt"
        with patch.dict(
            os.environ,
            {"FAKE_MARIADB_ACTIVE_ROLE": "1", "FAKE_DUMP_ARGV_FILE": str(dump_argv)},
        ):
            with self.assertRaisesRegex(BackupError, "Aktive Datenbankrollen"):
                self.runner().run()
        self.assertFalse(dump_argv.exists())
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_write_capable_data_user_is_rejected(self) -> None:
        with patch.dict(os.environ, {"FAKE_MARIADB_GRANTS_MODE": "wide"}):
            with self.assertRaisesRegex(BackupError, "rechte"):
                self.runner().run()
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_grant_option_is_rejected_before_dump(self) -> None:
        with patch.dict(os.environ, {"FAKE_MARIADB_GRANTS_MODE": "grant-option"}):
            with self.assertRaises(BackupError):
                self.runner().run()
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_wrong_current_user_is_rejected_before_dump(self) -> None:
        with patch.dict(os.environ, {"FAKE_MARIADB_GRANTS_MODE": "wrong-current-user"}):
            with self.assertRaises(BackupError):
                self.runner().run()
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])

    def test_wrong_grantee_is_rejected_before_dump(self) -> None:
        with patch.dict(os.environ, {"FAKE_MARIADB_GRANTS_MODE": "wrong-grantee"}):
            with self.assertRaises(BackupError):
                self.runner().run()
        self.assertEqual(list(self.target.glob("*.sql.gz")), [])


if __name__ == "__main__":
    unittest.main()
