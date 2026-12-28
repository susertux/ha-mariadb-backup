from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.config import ConfigError, config_from_mapping  # noqa: E402
from app.secretfiles import (  # noqa: E402
    SecretFileError,
    inspect_secret_parent,
    read_secret_file,
)
import app.config as config_module  # noqa: E402


def identity(info: os.stat_result) -> tuple[int, int]:
    return (info.st_dev, info.st_ino)


class SecretFileTests(unittest.TestCase):
    def test_expected_parent_swap_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            parent = root / "secrets"
            parent.mkdir(mode=0o700)
            secret = parent / "data.password"
            secret.write_bytes(b"original-test-value")
            secret.chmod(0o600)
            root_info = root.stat()
            parent_info = parent.stat()

            parent.rename(root / "original-secrets")
            parent.mkdir(mode=0o700)
            replacement = parent / "data.password"
            replacement.write_bytes(b"replacement-test-value")
            replacement.chmod(0o600)

            with self.assertRaises(SecretFileError):
                read_secret_file(
                    secret,
                    allowed_root=root,
                    expected_root=identity(root_info),
                    expected_parent=identity(parent_info),
                )
            self.assertEqual(replacement.read_bytes(), b"replacement-test-value")

    def test_config_passes_retained_parent_identity(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            root.mkdir(mode=0o700)
            parent = root / "secrets"
            parent.mkdir(mode=0o700)
            data = parent / "data.password"
            data.write_bytes(b"data-test-value")
            data.chmod(0o600)
            values = {
                "db_user": "data-user",
                "db_password_file": str(data),
                "target_dir": str(root / "backups"),
            }
            real_read = config_module.read_secret_file
            swapped = False

            def swapping_read(path, **kwargs):
                nonlocal swapped
                if not swapped:
                    swapped = True
                    parent.rename(root / "original-secrets")
                    parent.mkdir(mode=0o700)
                    replacement = parent / Path(path).name
                    replacement.write_bytes(b"replacement-test-value")
                    replacement.chmod(0o600)
                return real_read(path, **kwargs)

            with mock.patch("app.config.read_secret_file", side_effect=swapping_read):
                with self.assertRaises(ConfigError):
                    config_from_mapping(values, allowed_roots=(root,), environ={})
            self.assertTrue(swapped)
            self.assertEqual(
                (parent / "data.password").read_bytes(),
                b"replacement-test-value",
            )

    def test_intermediate_symlink_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            root.mkdir(mode=0o700)
            outside = base / "outside"
            outside.mkdir(mode=0o700)
            secret = outside / "data.password"
            secret.write_bytes(b"outside-test-value")
            secret.chmod(0o600)
            ancestor = root / "ancestor"
            ancestor.symlink_to(outside, target_is_directory=True)
            with self.assertRaises(SecretFileError):
                inspect_secret_parent(ancestor / "data.password", allowed_root=root)
            self.assertEqual(secret.read_bytes(), b"outside-test-value")

    def test_missing_parent_is_rejected_during_validation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            with self.assertRaises(SecretFileError):
                inspect_secret_parent(
                    root / "missing" / "data.password", allowed_root=root
                )

    def test_intermediate_rename_after_validation_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            root.mkdir(mode=0o700)
            ancestor = root / "ancestor"
            ancestor.mkdir(mode=0o700)
            parent = ancestor / "secrets"
            parent.mkdir(mode=0o700)
            data = parent / "data.password"
            data.write_bytes(b"data-test-value")
            data.chmod(0o600)
            outside = base / "outside"
            outside.mkdir(mode=0o700)
            outside_parent = outside / "secrets"
            outside_parent.mkdir(mode=0o700)
            replacement = outside_parent / "data.password"
            replacement.write_bytes(b"replacement-test-value")
            replacement.chmod(0o600)
            values = {
                "db_user": "data-user",
                "db_password_file": str(data),
                "target_dir": str(root / "backups"),
            }
            real_read = config_module.read_secret_file
            swapped = False

            def swapping_read(path, **kwargs):
                nonlocal swapped
                if not swapped:
                    swapped = True
                    ancestor.rename(root / "original-ancestor")
                    outside.rename(ancestor)
                return real_read(path, **kwargs)

            with mock.patch("app.config.read_secret_file", side_effect=swapping_read):
                with self.assertRaises(ConfigError):
                    config_from_mapping(values, allowed_roots=(root,), environ={})
            self.assertTrue(swapped)
            self.assertEqual(
                (root / "original-ancestor" / "secrets" / "data.password").read_bytes(),
                b"data-test-value",
            )
            self.assertEqual(
                (ancestor / "secrets" / "data.password").read_bytes(),
                b"replacement-test-value",
            )

    def test_matching_identities_still_read(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            parent = root / "secrets"
            parent.mkdir(mode=0o700)
            secret = parent / "data.password"
            secret.write_bytes(b"test-value\n")
            secret.chmod(0o600)
            self.assertEqual(
                read_secret_file(
                    secret,
                    allowed_root=root,
                    expected_root=identity(root.stat()),
                    expected_parent=identity(parent.stat()),
                ),
                "test-value",
            )


if __name__ == "__main__":
    unittest.main()
