"""Lesen kleiner Secret-Dateien ohne deren Inhalt zu protokollieren."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from .safefs import SafeDirectory, SafePathError


class SecretFileError(ValueError):
    """Die Secret-Datei erfüllt die Sicherheitsanforderungen nicht."""


def _absolute(path: str | Path) -> Path:
    return Path(os.path.abspath(os.fspath(path)))


def _open_parent(
    candidate: Path,
    *,
    allowed_root: Path,
    expected_root: tuple[int, int] | None = None,
) -> SafeDirectory:
    try:
        return SafeDirectory.open(
            candidate.parent,
            create=False,
            allow_root=True,
            target_mode=0o700,
            allowed_root=allowed_root,
            root_device=expected_root[0] if expected_root else None,
            root_inode=expected_root[1] if expected_root else None,
        )
    except SafePathError as error:
        raise SecretFileError(str(error)) from error
    except OSError as error:
        raise SecretFileError(
            f"Secret-Verzeichnis nicht sicher öffnbar: {candidate.parent}"
        ) from error


def _check_parent(path: Path, info: os.stat_result) -> None:
    if not stat.S_ISDIR(info.st_mode):
        raise SecretFileError(f"Secret-Verzeichnis ist kein echtes Verzeichnis: {path}")
    if stat.S_IMODE(info.st_mode) != 0o700:
        raise SecretFileError(f"Secret-Verzeichnis muss genau Modus 0700 haben: {path}")
    if info.st_uid not in {0, os.geteuid()}:
        raise SecretFileError(f"Secret-Verzeichnis hat einen unerwarteten Besitzer: {path}")


def inspect_secret_parent(
    path: str | Path, *, allowed_root: Path
) -> tuple[os.stat_result, os.stat_result]:
    """Liefert Wurzel- und Parent-Identität aus einem dirfd-Walk."""

    candidate = _absolute(path)
    with _open_parent(candidate, allowed_root=allowed_root) as directory:
        if directory.root_info is None:
            raise SecretFileError(f"Secret-Wurzel ist nicht prüfbar: {allowed_root}")
        parent_info = os.fstat(directory.fd)
        _check_parent(candidate.parent, parent_info)
        return directory.root_info, parent_info


def read_secret_file(
    path: str | Path,
    *,
    allowed_root: Path,
    expected_root: tuple[int, int],
    expected_parent: tuple[int, int],
) -> str:
    """Liest eine Datei relativ zum erneut geprüften Parent-dirfd."""

    candidate = _absolute(path)
    descriptor: int | None = None
    try:
        with _open_parent(
            candidate, allowed_root=allowed_root, expected_root=expected_root
        ) as directory:
            parent_info = os.fstat(directory.fd)
            _check_parent(candidate.parent, parent_info)
            if (parent_info.st_dev, parent_info.st_ino) != expected_parent:
                raise SecretFileError(
                    f"Secret-Verzeichnis wurde ausgetauscht: {candidate.parent}"
                )
            descriptor = os.open(
                candidate.name,
                os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0),
                dir_fd=directory.fd,
            )
            info = os.fstat(descriptor)
            if not stat.S_ISREG(info.st_mode):
                raise SecretFileError(f"Secret-Datei ist keine reguläre Datei: {candidate}")
            if info.st_uid not in {0, os.geteuid()}:
                raise SecretFileError(f"Secret-Datei hat einen unerwarteten Besitzer: {candidate}")
            if stat.S_IMODE(info.st_mode) != 0o600:
                raise SecretFileError(f"Secret-Datei muss genau Modus 0600 haben: {candidate}")
            if info.st_nlink != 1:
                raise SecretFileError(f"Secret-Datei darf keinen Hardlink haben: {candidate}")
            if info.st_size > 4096:
                raise SecretFileError(f"Secret-Datei ist größer als 4096 Bytes: {candidate}")
            chunks: list[bytes] = []
            remaining = 4097
            while remaining:
                chunk = os.read(descriptor, min(4096, remaining))
                if not chunk:
                    break
                chunks.append(chunk)
                remaining -= len(chunk)
            raw = b"".join(chunks)
    except SecretFileError:
        raise
    except OSError as error:
        raise SecretFileError(f"Secret-Datei nicht sicher lesbar: {candidate}") from error
    finally:
        if descriptor is not None:
            os.close(descriptor)

    if len(raw) > 4096:
        raise SecretFileError(f"Secret-Datei ist größer als 4096 Bytes: {candidate}")
    try:
        value = raw.decode("utf-8")
    except UnicodeDecodeError as error:
        raise SecretFileError(f"Secret-Datei ist nicht UTF-8-kodiert: {candidate}") from error
    if value.endswith("\n"):
        value = value[:-1]
        if value.endswith("\r"):
            value = value[:-1]
    if not value.strip():
        raise SecretFileError(f"Secret-Datei ist leer: {candidate}")
    if any(ord(char) < 32 or ord(char) == 127 for char in value):
        raise SecretFileError(f"Secret-Datei enthält Steuerzeichen: {candidate}")
    return value
