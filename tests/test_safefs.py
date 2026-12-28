from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "addons" / "ha-mariadb-backup"))

from app.safefs import SafeDirectory, SafePathError  # noqa: E402


class SafeDirectoryTests(unittest.TestCase):
    def test_symlink_is_not_followed(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            target = root / "target"
            target.mkdir(mode=0o700)
            outside = root / "outside.txt"
            outside.write_bytes("unverändert".encode())
            os.symlink(outside, target / "link")
            with SafeDirectory.open(target) as directory:
                with self.assertRaises((OSError, SafePathError)):
                    directory.open_file("link", os.O_WRONLY | os.O_TRUNC)
            self.assertEqual(outside.read_bytes(), "unverändert".encode())

    def test_unlink_checks_expected_inode(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            target.mkdir(mode=0o700)
            with SafeDirectory.open(target) as directory:
                first_name, first_fd = directory.create_file("first-", "")
                os.write(first_fd, b"first")
                first_info = os.fstat(first_fd)
                os.close(first_fd)
                _second_name, second_fd = directory.create_file("second-", "")
                second_info = os.fstat(second_fd)
                os.close(second_fd)
                with self.assertRaises(SafePathError):
                    directory.unlink(first_name, expected=second_info)
                self.assertTrue((target / first_name).exists())
                directory.unlink(first_name, expected=first_info)
                self.assertFalse((target / first_name).exists())

    def test_group_writable_target_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "target"
            target.mkdir(mode=0o700)
            target.chmod(0o777)
            try:
                with self.assertRaises(SafePathError):
                    SafeDirectory.open(target)
            finally:
                target.chmod(0o700)

    def test_missing_target_is_created_without_group_write(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            target = Path(temporary) / "new" / "backups"
            with SafeDirectory.open(target):
                pass
            self.assertTrue(target.is_dir())
            self.assertEqual(target.stat().st_mode & 0o022, 0)

    def test_root_swap_after_validation_is_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            root.mkdir(mode=0o700)
            target = root / "backups"
            target.mkdir(mode=0o700)
            root_info = root.stat()
            sentinel = base / "outside-sentinel"
            sentinel.write_bytes(b"unveraendert")

            root.rename(base / "original-root")
            root.mkdir(mode=0o700)
            (root / "backups").mkdir(mode=0o700)

            with self.assertRaises(SafePathError):
                SafeDirectory.open(
                    target,
                    allowed_root=root,
                    root_device=root_info.st_dev,
                    root_inode=root_info.st_ino,
                )
            self.assertEqual(sentinel.read_bytes(), b"unveraendert")

    def test_swap_during_walk_cannot_redirect_to_outside(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            root = base / "root"
            root.mkdir(mode=0o700)
            target = root / "backups"
            target.mkdir(mode=0o700)
            root_info = root.stat()
            outside = base / "outside"
            outside.mkdir(mode=0o700)
            sentinel = outside / "sentinel"
            sentinel.write_bytes(b"unveraendert")
            real_open = os.open
            swapped = False

            def swapping_open(path, flags, *args, **kwargs):
                nonlocal swapped
                if path == "backups" and not swapped:
                    swapped = True
                    root.rename(base / "original-root")
                    root.mkdir(mode=0o700)
                    (root / "backups").symlink_to(
                        outside, target_is_directory=True
                    )
                return real_open(path, flags, *args, **kwargs)

            with mock.patch("app.safefs.os.open", side_effect=swapping_open):
                with self.assertRaises(SafePathError):
                    SafeDirectory.open(
                        target,
                        allowed_root=root,
                        root_device=root_info.st_dev,
                        root_inode=root_info.st_ino,
                    )
            self.assertTrue(swapped)
            self.assertEqual(sentinel.read_bytes(), b"unveraendert")
            self.assertEqual(list(outside.iterdir()), [sentinel])

    def test_untrusted_writable_ancestor_is_rejected_before_creation(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            root.mkdir(mode=0o700)
            ancestor = root / "ancestor"
            ancestor.mkdir(mode=0o777)
            ancestor.chmod(0o777)
            target = ancestor / "backups"
            try:
                with self.assertRaises(SafePathError):
                    SafeDirectory.open(target, allowed_root=root)
                self.assertFalse(target.exists())
            finally:
                ancestor.chmod(0o700)

    def test_trusted_root_group_ancestor_remains_supported(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            root.mkdir(mode=0o700)
            ancestor = root / "ancestor"
            ancestor.mkdir(mode=0o770)
            ancestor.chmod(0o770)
            target = ancestor / "backups"
            with SafeDirectory.open(target, allowed_root=root) as directory:
                self.assertEqual(directory.root_path, root)
                self.assertEqual(directory.relative_path, Path("ancestor/backups"))
            self.assertEqual(target.stat().st_mode & 0o022, 0)


if __name__ == "__main__":
    unittest.main()
