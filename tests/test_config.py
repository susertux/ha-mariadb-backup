from __future__ import annotations

import json
import os
import struct
import sys
import tempfile
import unittest
from pathlib import Path

import yaml

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app import __version__  # noqa: E402
from app.config import (  # noqa: E402
    AppConfig,
    ConfigError,
    DEFAULT_OPTIONS,
    config_from_mapping,
    load_config,
)


class ConfigTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.data_file = self.root / "data.password"
        self.write_secret(self.data_file, "test-secret")
        self.values = {
            "db_host": "db.internal",
            "db_port": 3306,
            "db_name": "homeassistant",
            "db_user": "backup",
            "db_password_file": str(self.data_file),
            "schedule": "04:00",
            "timezone": "Europe/Berlin",
            "target_dir": str(self.root / "backups"),
            "retention_days": 14,
            "gzip_level": 6,
            "dump_timeout_seconds": 30,
            "run_on_start": False,
        }

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    @staticmethod
    def write_secret(path: Path, value: str, mode: int = 0o600) -> None:
        path.write_text(value, encoding="utf-8")
        path.chmod(mode)

    def config(self, **changes):
        values = dict(self.values)
        values.update(changes)
        return config_from_mapping(values, allowed_roots=(self.root,), environ={})

    def test_valid_config_and_secret_redaction(self) -> None:
        config = self.config()
        self.assertEqual(config.db_port, 3306)
        self.assertEqual(config.target_dir, self.root / "backups")
        self.assertEqual(config.db_password, "test-secret")
        self.assertEqual(config.safe_dict()["db_password"], "***")
        self.assertNotIn("db_metadata_user", config.safe_dict())
        self.assertNotIn("db_metadata_password_file", config.safe_dict())
        self.assertNotIn("run_once", config.safe_dict())
        self.assertNotIn("test-secret", repr(config))
        self.assertNotIn("test-secret", json.dumps(config.safe_dict()))

    def test_environment_can_supply_secret_path_and_binaries(self) -> None:
        other_data = self.root / "other-data.password"
        self.write_secret(other_data, "from-file")
        config = config_from_mapping(
            self.values,
            allowed_roots=(self.root,),
            environ={
                "HA_MARIADB_BACKUP_DB_PASSWORD_FILE": str(other_data),
                "HA_MARIADB_BACKUP_DUMP_BINARY": "/usr/bin/mariadb-dump",
                "HA_MARIADB_BACKUP_MARIADB_BINARY": "/usr/bin/mariadb",
            },
        )
        self.assertEqual(config.db_password, "from-file")
        self.assertEqual(config.dump_binary, "/usr/bin/mariadb-dump")
        self.assertEqual(config.mariadb_binary, "/usr/bin/mariadb")

    def test_metadata_environment_is_rejected_with_migration_hint(self) -> None:
        with self.assertRaisesRegex(ConfigError, "METADATA_PASSWORD_FILE"):
            config_from_mapping(
                self.values,
                allowed_roots=(self.root,),
                environ={"HA_MARIADB_BACKUP_METADATA_PASSWORD_FILE": "old"},
            )

    def test_metadata_options_are_rejected_with_migration_hint(self) -> None:
        for key in ("db_metadata_user", "db_metadata_password_file"):
            with self.subTest(key=key), self.assertRaisesRegex(ConfigError, "Einzelkonto"):
                self.config(**{key: "old"})

    def test_run_once_option_is_rejected_with_migration_hint(self) -> None:
        for value in (True, False):
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, "--once"):
                self.config(run_once=value)

    def test_raw_password_environment_is_rejected(self) -> None:
        with self.assertRaisesRegex(ConfigError, "db_password_file"):
            config_from_mapping(
                self.values,
                allowed_roots=(self.root,),
                environ={"HA_MARIADB_BACKUP_DB_PASSWORD": "must-not-be-used"},
            )

    def test_legacy_password_option_is_rejected_with_migration_hint(self) -> None:
        for value in ("test-secret", "", None):
            values = dict(self.values)
            values["db_password"] = value
            with self.subTest(value=value), self.assertRaisesRegex(ConfigError, "db_password_file"):
                config_from_mapping(values, allowed_roots=(self.root,), environ={})

    def test_target_must_be_below_allowed_root(self) -> None:
        with self.assertRaises(ConfigError):
            self.config(target_dir="/etc")
        with self.assertRaises(ConfigError):
            self.config(target_dir=str(self.root))
        with self.assertRaises(ConfigError):
            self.config(target_dir="relative/path")
        with self.assertRaises(ConfigError):
            self.config(target_dir=str(self.root / ".." / "outside"))

    def test_relative_target_is_rejected_even_inside_allowed_root(self) -> None:
        previous = Path.cwd()
        os.chdir(self.root)
        try:
            with self.assertRaises(ConfigError):
                self.config(target_dir="backups")
        finally:
            os.chdir(previous)

    def test_invalid_values_are_rejected(self) -> None:
        for changes in (
            {"schedule": "25:00"},
            {"schedule": "04:60"},
            {"timezone": "Not/AZone"},
            {"db_port": 0},
            {"db_port": True},
            {"retention_days": -1},
            {"gzip_level": 10},
            {"db_name": "bad;name"},
            {"db_password_file": "relative.password"},
            {"schedule": []},
            {"timezone": []},
            {"db_host": 123},
            {"retry_attempts": True},
            {"retry_attempts": 0},
            {"retry_backoff_seconds": -1},
        ):
            with self.subTest(changes=changes), self.assertRaises(ConfigError):
                self.config(**changes)

    def test_secret_file_permissions_and_file_types_are_enforced(self) -> None:
        self.write_secret(self.data_file, "test-secret", mode=0o640)
        with self.assertRaisesRegex(ConfigError, "0600"):
            self.config()
        self.write_secret(self.data_file, "test-secret")
        link = self.root / "link.password"
        link.symlink_to(self.data_file)
        with self.assertRaises(ConfigError):
            self.config(db_password_file=str(link))
        hardlink = self.root / "hardlink.password"
        os.link(self.data_file, hardlink)
        with self.assertRaises(ConfigError):
            self.config(db_password_file=str(hardlink))

    def test_secret_parent_directory_must_be_private(self) -> None:
        public = self.root / "public"
        public.mkdir(mode=0o755)
        public.chmod(0o755)
        secret = public / "data.password"
        self.write_secret(secret, "test-secret")
        with self.assertRaisesRegex(ConfigError, "0700"):
            self.config(db_password_file=str(secret))

    def test_secret_file_content_is_validated_without_disclosure(self) -> None:
        for content in ("", "   ", "bad\nvalue", "CHANGE_ME"):
            self.write_secret(self.data_file, content)
            with self.subTest(content=content), self.assertRaises(ConfigError) as caught:
                self.config()
            self.assertNotIn("bad\nvalue", str(caught.exception))
        self.write_secret(self.data_file, "x" * 4097)
        with self.assertRaises(ConfigError):
            self.config()

    def test_unknown_key_is_rejected(self) -> None:
        with self.assertRaises(ConfigError):
            self.config(unexpected=True)

    def test_symlink_in_target_path_is_rejected(self) -> None:
        actual = self.root / "actual"
        actual.mkdir()
        link = self.root / "link"
        link.symlink_to(actual, target_is_directory=True)
        with self.assertRaises(ConfigError):
            self.config(target_dir=str(link / "backups"))

    def test_json_loading_and_invalid_json(self) -> None:
        path = self.root / "options.json"
        path.write_text(json.dumps(self.values), encoding="utf-8")
        config = load_config(path, allowed_roots=(self.root,), environ={})
        self.assertEqual(config.db_name, "homeassistant")
        path.write_text("not json", encoding="utf-8")
        with self.assertRaises(ConfigError):
            load_config(path, allowed_roots=(self.root,), environ={})
        path.write_bytes(b"\xff\xfe")
        with self.assertRaises(ConfigError):
            load_config(path, allowed_roots=(self.root,), environ={})

    def test_retention_default_is_consistent(self) -> None:
        addon = PROJECT_ROOT / "addons" / "ha-mariadb-backup"
        config = yaml.safe_load((addon / "config.yaml").read_text(encoding="utf-8"))
        self.assertEqual(DEFAULT_OPTIONS["retention_days"], 3)
        self.assertEqual(AppConfig().retention_days, 3)
        self.assertEqual(config["options"]["retention_days"], 3)
        for name in ("options.json", "options.demo.json"):
            with self.subTest(example=name):
                example = json.loads((PROJECT_ROOT / "examples" / name).read_text(encoding="utf-8"))
                self.assertEqual(example["retention_days"], 3)

    def test_app_version_is_consistent_across_metadata(self) -> None:
        addon = PROJECT_ROOT / "addons" / "ha-mariadb-backup"
        config = yaml.safe_load((addon / "config.yaml").read_text(encoding="utf-8"))
        dockerfile = (addon / "Dockerfile").read_text(encoding="utf-8")
        self.assertEqual(__version__, config["version"])
        self.assertEqual(config["image"], "ghcr.io/susertux/ha-mariadb-backup")
        self.assertIn(f"ARG APP_VERSION={config['version']}\n", dockerfile)
        self.assertIn(
            'LABEL org.opencontainers.image.version="${APP_VERSION}"',
            dockerfile,
        )

    def test_app_logo_is_a_landscape_png(self) -> None:
        logo = PROJECT_ROOT / "addons" / "ha-mariadb-backup" / "logo.png"
        data = logo.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(data[12:16], b"IHDR")
        width, height = struct.unpack(">II", data[16:24])
        self.assertGreater(width, height)
        self.assertGreaterEqual(width, 250)
        self.assertGreaterEqual(height, 100)

    def test_app_icon_is_a_square_png(self) -> None:
        icon = PROJECT_ROOT / "addons" / "ha-mariadb-backup" / "icon.png"
        data = icon.read_bytes()
        self.assertEqual(data[:8], b"\x89PNG\r\n\x1a\n")
        self.assertEqual(data[12:16], b"IHDR")
        width, height = struct.unpack(">II", data[16:24])
        self.assertEqual(width, height)
        self.assertGreaterEqual(width, 128)

    def test_option_translations_cover_schema_in_english_and_german(self) -> None:
        addon = PROJECT_ROOT / "addons" / "ha-mariadb-backup"
        config = yaml.safe_load((addon / "config.yaml").read_text(encoding="utf-8"))
        schema_keys = set(config["schema"])
        for language in ("en", "de"):
            with self.subTest(language=language):
                path = addon / "translations" / f"{language}.yaml"
                translated = yaml.safe_load(path.read_text(encoding="utf-8"))
                options = translated["configuration"]
                self.assertEqual(set(options), schema_keys)
                for key, entry in options.items():
                    self.assertIsInstance(entry, dict)
                    self.assertTrue(entry.get("name"), f"{language}:{key} name")
                    self.assertTrue(entry.get("description"), f"{language}:{key} description")

    def test_apache_license_and_copyright_are_present(self) -> None:
        license_text = (PROJECT_ROOT / "LICENSE").read_text(encoding="utf-8")
        self.assertTrue(license_text.startswith("Copyright 2026 susertux\n"))
        self.assertIn("Apache License", license_text)
        self.assertIn("Version 2.0, January 2004", license_text)
        self.assertIn("END OF TERMS AND CONDITIONS", license_text)


if __name__ == "__main__":
    unittest.main()
