from __future__ import annotations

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
