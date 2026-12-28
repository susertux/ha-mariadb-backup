from __future__ import annotations

import fnmatch
import json
import sys
import tempfile
import unittest
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.status import StatusStore  # noqa: E402


class StatusTests(unittest.TestCase):
    def test_status_is_atomic_and_readable(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            store = StatusStore(path)
            store.write({"state": "success", "last_file": "backup.sql.gz"})
            self.assertEqual(store.read()["state"], "success")
            self.assertEqual(json.loads(path.read_text())["last_file"], "backup.sql.gz")
            self.assertEqual(list(path.parent.glob(".status-*.tmp")), [])

    def test_invalid_existing_status_does_not_crash_reader(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_text("not json", encoding="utf-8")
            self.assertEqual(StatusStore(path).read(), {})

    def test_wrong_field_type_is_unusable_and_quarantined(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_text(json.dumps({"state": "success", "last_name": 42}), encoding="utf-8")
            store = StatusStore(path)
            result = store.read_with_state()
            self.assertTrue(result.present)
            self.assertFalse(result.usable)
            self.assertEqual(result.value, {})
            self.assertFalse(path.exists())
            store.close()

    def test_non_finite_json_numbers_are_rejected(self) -> None:
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(constant=constant), tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "status.json"
                path.write_text(
                    '{"state":"success","last_file":"backup.sql.gz",'
                    f'"duration_seconds":{constant}}}',
                    encoding="utf-8",
                )
                store = StatusStore(path)
                result = store.read_with_state()
                self.assertTrue(result.present)
                self.assertFalse(result.usable)
                self.assertFalse(path.exists())
                store.close()

    def test_raw_alert_detail_is_quarantined(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_text(
                json.dumps(
                    {
                        "state": "idle",
                        "alerts": {
                            "backup_failure": {
                                "since": "2026-01-01T04:00:00+00:00",
                                "detail": "roh\ntest-secret",
                            }
                        },
                    }
                ),
                encoding="utf-8",
            )
            store = StatusStore(path)
            result = store.read_with_state()
            self.assertTrue(result.present)
            self.assertFalse(result.usable)
            self.assertFalse(path.exists())
            store.close()

    def test_rollback_rename_preserves_idle_status(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_text(json.dumps({"state": "idle"}), encoding="utf-8")
            store = StatusStore(path)
            self.assertTrue(store.read_with_state().usable)
            store.close()

            reviewed = path.with_name(".status-pre-rollback-20260128T040000Z.json")
            path.rename(reviewed)
            rollback_store = StatusStore(path)
            result = rollback_store.read_with_state()
            self.assertFalse(result.present)
            self.assertTrue(result.usable)
            rollback_store.close()

            self.assertEqual(json.loads(reviewed.read_text(encoding="utf-8"))["state"], "idle")
            self.assertTrue(fnmatch.fnmatchcase(reviewed.name, ".status-*"))
            self.assertEqual(list(path.parent.glob("status.corrupt-*.json")), [])

    def test_invalid_utf8_is_quarantined(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "status.json"
            path.write_bytes(b"\xff\xfe\x00")
            store = StatusStore(path)
            self.assertEqual(store.read(), {})
            self.assertFalse(path.exists())
            self.assertEqual(len(list(path.parent.glob("status.corrupt-*.json"))), 1)
            store.close()


if __name__ == "__main__":
    unittest.main()
