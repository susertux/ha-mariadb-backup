from __future__ import annotations

import copy
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import sys
import tarfile
import tempfile
import unittest

PROJECT_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = PROJECT_ROOT / "scripts" / "sanitize-supervisor-backup.py"
SPEC = importlib.util.spec_from_file_location("sanitize_supervisor_backup", SCRIPT)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)
SanitizeError = MODULE.SanitizeError
sanitize_backup = MODULE.sanitize_backup


def _tar_info(name: str, data: bytes | None = None, directory: bool = False) -> tarfile.TarInfo:
    info = tarfile.TarInfo(name)
    info.mode = 0o700 if directory else 0o600
    info.mtime = 1700000000
    if directory:
        info.type = tarfile.DIRTYPE
        info.size = 0
    else:
        info.size = len(data or b"")
    return info


def _add_bytes(archive: tarfile.TarFile, name: str, data: bytes) -> None:
    archive.addfile(_tar_info(name, data), io.BytesIO(data))


def _make_archive(
    path: Path,
    *,
    app_slug: str = "local_ha-mariadb-backup-v2",
    backup_slug: str = "1234abcd",
    ingress: bool = False,
    hassio_api: bool = False,
    access_token: str | None = None,
    protected: bool = False,
    token: object = "ingress-canary",
    backup_type: str = "partial",
    folders: list[str] | None = None,
    addons: list[object] | None = None,
    system_slug: str | None = None,
    options: dict[str, object] | None = None,
) -> dict:
    addon = {
        "state": "stopped",
        "system": {
            "slug": system_slug or app_slug.removeprefix("local_"),
            "ingress": ingress,
            "hassio_api": hassio_api,
            "name": "Test App",
        },
        "user": {
            "ingress_token": token,
            "options": (
                {"target_dir": "/share/test", "retention_days": 14}
                if options is None
                else options
            ),
            "version": "0.2.0",
        },
        "version": "0.2.0",
    }
    if access_token is not None:
        addon["user"]["access_token"] = access_token
    backup = {
        "addons": (
            [{"name": "Test App", "size": 123, "slug": app_slug, "version": "0.2.0"}]
            if addons is None
            else addons
        ),
        "compressed": True,
        "date": "2026-12-27T20:00:00.000000+00:00",
        "extra": None,
        "folders": [] if folders is None else folders,
        "homeassistant": None,
        "name": "Token migration test",
        "protected": protected,
        "repositories": ["local"],
        "slug": backup_slug,
        "supervisor_version": "2026.12.0",
        "type": backup_type,
        "version": "1",
    }
    inner_buffer = io.BytesIO()
    with tarfile.open(fileobj=inner_buffer, mode="w:gz") as inner:
        inner.addfile(_tar_info(".", directory=True))
        _add_bytes(inner, "./addon.json", json.dumps(addon).encode())
        _add_bytes(inner, "./image.tar", b"unchanged-image-payload")
        inner.addfile(_tar_info("data", directory=True))
    inner_data = inner_buffer.getvalue()
    with tarfile.open(path, mode="w") as outer:
        _add_bytes(outer, "./backup.json", json.dumps(backup).encode())
        _add_bytes(outer, f"{app_slug}.tar.gz", inner_data)
    path.chmod(0o600)
    return {"addon": addon, "backup": backup, "inner": inner_data}


def _read_archive(path: Path, app_slug: str) -> tuple[dict, dict, bytes]:
    with tarfile.open(path, mode="r:") as outer:
        backup = json.load(outer.extractfile("./backup.json"))
        inner_data = outer.extractfile(f"{app_slug}.tar.gz").read()
    with tarfile.open(fileobj=io.BytesIO(inner_data), mode="r:gz") as inner:
        addon = json.load(inner.extractfile("./addon.json"))
        payload = inner.extractfile("./image.tar").read()
        names = inner.getnames()
    assert "." in names and "data" in names
    return backup, addon, payload


class SupervisorBackupSanitizerTests(unittest.TestCase):
    def test_success_changes_only_backup_slug_and_ingress_token(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.tar"
            output = root / "output.tar"
            original = _make_archive(source)
            source_hash = hashlib.sha256(source.read_bytes()).hexdigest()
            result = sanitize_backup(
                source, output, "local_ha-mariadb-backup-v2", slug_factory=lambda: "5678efab"
            )
            backup, addon, payload = _read_archive(output, "local_ha-mariadb-backup-v2")
            expected_backup = copy.deepcopy(original["backup"])
            expected_backup["slug"] = "5678efab"
            expected_addon = copy.deepcopy(original["addon"])
            expected_addon["user"]["ingress_token"] = ""
            self.assertEqual(backup, expected_backup)
            self.assertEqual(addon, expected_addon)
            self.assertEqual(payload, b"unchanged-image-payload")
            self.assertEqual(hashlib.sha256(source.read_bytes()).hexdigest(), source_hash)
            self.assertEqual(stat.S_IMODE(output.stat().st_mode), 0o600)
            self.assertEqual(result["backup_slug"], "5678efab")
            self.assertNotIn("ingress-canary", json.dumps(result))

    def test_access_token_removal_preserves_literal_options(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.tar"
            output = root / "output.tar"
            options = {"db_password": "literal-canary", "retention_days": 14}
            original = _make_archive(
                source, access_token="access-canary", options=options
            )
            result = sanitize_backup(
                source,
                output,
                "local_ha-mariadb-backup-v2",
                slug_factory=lambda: "5678efab",
                remove_access_token=True,
            )
            backup, addon, payload = _read_archive(output, "local_ha-mariadb-backup-v2")
            expected_backup = copy.deepcopy(original["backup"])
            expected_backup["slug"] = "5678efab"
            expected_addon = copy.deepcopy(original["addon"])
            expected_addon["user"]["ingress_token"] = ""
            del expected_addon["user"]["access_token"]
            self.assertEqual(backup, expected_backup)
            self.assertEqual(addon, expected_addon)
            self.assertEqual(addon["user"]["options"], options)
            self.assertEqual(payload, b"unchanged-image-payload")
            self.assertTrue(result["access_token_removed"])
            self.assertTrue(result["options_unchanged"])
            self.assertNotIn("canary", json.dumps(result))

    def test_rejects_unsafe_or_ambiguous_archives(self) -> None:
        cases = {
            "ingress": {"ingress": True},
            "supervisor_api": {"hassio_api": True},
            "access_token": {"access_token": "access-canary"},
            "protected": {"protected": True},
            "missing_token": {"token": None},
            "full_backup": {"backup_type": "full"},
            "folders": {"folders": ["share"]},
            "wrong_app": {"addons": ["local_other"]},
            "wrong_system_slug": {"system_slug": "other"},
        }
        for name, changes in cases.items():
            with self.subTest(name=name), tempfile.TemporaryDirectory() as temporary:
                root = Path(temporary)
                source = root / "source.tar"
                _make_archive(source, **changes)
                with self.assertRaises(SanitizeError) as caught:
                    sanitize_backup(
                        source,
                        root / "output.tar",
                        "local_ha-mariadb-backup-v2",
                        slug_factory=lambda: "5678efab",
                    )
                self.assertNotIn("canary", str(caught.exception))
                self.assertFalse((root / "output.tar").exists())

    def test_never_overwrites_output(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.tar"
            output = root / "output.tar"
            _make_archive(source)
            output.write_bytes(b"sentinel")
            output.chmod(0o600)
            with self.assertRaises(SanitizeError):
                sanitize_backup(
                    source,
                    output,
                    "local_ha-mariadb-backup-v2",
                    slug_factory=lambda: "5678efab",
                )
            self.assertEqual(output.read_bytes(), b"sentinel")

    def test_rejects_group_or_world_readable_source(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.tar"
            _make_archive(source)
            source.chmod(0o644)
            with self.assertRaises(SanitizeError):
                sanitize_backup(
                    source,
                    root / "output.tar",
                    "local_ha-mariadb-backup-v2",
                    slug_factory=lambda: "5678efab",
                )

    def test_rejects_unchanged_backup_slug(self) -> None:
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            source = root / "source.tar"
            _make_archive(source)
            with self.assertRaises(SanitizeError):
                sanitize_backup(
                    source,
                    root / "output.tar",
                    "local_ha-mariadb-backup-v2",
                    slug_factory=lambda: "1234abcd",
                )


if __name__ == "__main__":
    unittest.main()
